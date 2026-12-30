from datetime import timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from conftest import checkout_data
from edushop import orders as order_service
from edushop.models import (
    Address, Cart, CartItem, DeliveryZone, Order, OrderItem, OrderStatusEvent, PickupPoint, Product, ShopSettings,
)
from edupedia.models import School
from notifications.models import AdminNotification
from payments.models import Transaction, Wallet
from payments.receipts import receipt_lines
from payments.services import PaymentSettler
from tests.factories import ProductFactory, ProductVariantFactory, TransactionFactory, UserFactory
from tests.pesapal_mock import add_status, add_submit

pytestmark = pytest.mark.django_db

OPTIONS = '/api/v1/shop/checkout/options/'
QUOTE = '/api/v1/shop/checkout/quote/'
CHECKOUT = '/api/v1/shop/checkout/'
ORDERS = '/api/v1/shop/orders/'
ADDRESSES = '/api/v1/shop/addresses/'


def fill_cart(user, *lines):
    cart, _ = Cart.objects.get_or_create(user=user)
    for product, quantity, *variant in lines:
        CartItem.objects.create(cart=cart, product=product, quantity=quantity, variant=variant[0] if variant else None,
                                price_seen=product.price_for(variant[0] if variant else None))
    return cart


def place(client, delivery, **extra):
    return client.post(CHECKOUT, checkout_data(delivery, **extra), format='json')


def fund(user, amount):
    Wallet.for_user(user).credit(Decimal(amount), 'TOPUP')


# ---------------------------------------------------------------------------
# Options and quote
# ---------------------------------------------------------------------------
class TestOptionsAndQuote:
    def test_options(self, auth_client, delivery):
        PickupPoint.objects.create(name='Main shop', address='Kampala Road', fee=0)
        PickupPoint.objects.create(name='Closed', address='x', is_active=False)
        DeliveryZone.objects.create(name='Hidden', fee=1, is_active=False)
        fill_cart(auth_client.user, (ProductFactory(price=Decimal('10000')), 2))
        data = auth_client.get(OPTIONS).json()
        assert [z['name'] for z in data['zones']] == ['Test zone']
        assert data['zones'][0]['fee_now'] == '3000.00'
        assert [p['name'] for p in data['pickup_points']] == ['Main shop']
        assert data['school']['enabled'] is False
        assert data['delivery_needed'] is True and data['subtotal'] == '20000.00'
        assert data['addresses'] == [] and data['pending_order'] is None

    def test_quote_zone_fee_and_free_over(self, auth_client, delivery):
        fill_cart(auth_client.user, (ProductFactory(price=Decimal('10000')), 2))
        data = auth_client.post(QUOTE, checkout_data(delivery), format='json').json()
        assert (data['subtotal'], data['delivery_fee'], data['total']) == ('20000.00', '3000.00', '23000.00')
        assert data['can_place'] is True and data['errors'] == {}
        delivery['zone'].free_over = Decimal('20000')
        delivery['zone'].save()
        data = auth_client.post(QUOTE, checkout_data(delivery), format='json').json()
        assert data['delivery_fee'] == '0.00' and data['total'] == '20000.00'

    def test_quote_field_errors(self, auth_client, delivery):
        fill_cart(auth_client.user, (ProductFactory(), 1))
        data = auth_client.post(QUOTE, {'delivery_method': 'DELIVERY', 'address': {'phone': '12'}},
                                format='json').json()
        assert set(data['errors']) >= {'address.recipient_name', 'address.phone', 'address.address_line',
                                       'address.zone_id'}
        assert data['can_place'] is False
        data = auth_client.post(QUOTE, {}, format='json').json()
        assert 'delivery_method' in data['errors']

    def test_pickup_and_school(self, auth_client, delivery):
        fill_cart(auth_client.user, (ProductFactory(price=Decimal('10000')), 1))
        point = PickupPoint.objects.create(name='Main shop', address='Kampala Road', fee=Decimal('500'))
        data = auth_client.post(QUOTE, {'delivery_method': 'PICKUP', 'pickup_point_id': point.pk,
                                        'contact_phone': '0772000000'}, format='json').json()
        assert data['delivery_fee'] == '500.00' and data['delivery']['place'] == 'Main shop'

        school = School.objects.create(name='Hill School', slug='hill', location='Ntinda')
        body = {'delivery_method': 'SCHOOL', 'school_id': school.pk, 'learner_name': 'Amina',
                'learner_class': 'P.5', 'contact_phone': '0772000000'}
        data = auth_client.post(QUOTE, body, format='json').json()
        assert data['errors'] == {'delivery_method': 'Delivery to schools is not available right now.'}
        settings_row = ShopSettings.load()
        settings_row.school_delivery_enabled = True
        settings_row.school_delivery_fee = Decimal('2000')
        settings_row.save()
        data = auth_client.post(QUOTE, body, format='json').json()
        assert data['delivery_fee'] == '2000.00' and data['delivery']['place'] == 'Hill School'
        data = auth_client.post(QUOTE, {**body, 'learner_name': ''}, format='json').json()
        assert 'learner_name' in data['errors']

    def test_downloads_only_need_no_delivery(self, auth_client):
        fill_cart(auth_client.user, (ProductFactory(kind='DIGITAL', track_stock=False, price=Decimal('5000')), 1))
        data = auth_client.post(QUOTE, {}, format='json').json()
        assert data['delivery_needed'] is False and data['delivery_fee'] == '0.00' and data['can_place'] is True

    def test_quote_with_wallet(self, auth_client, delivery):
        fill_cart(auth_client.user, (ProductFactory(price=Decimal('10000')), 1))
        fund(auth_client.user, 4000)
        data = auth_client.post(QUOTE, checkout_data(delivery, use_wallet=True), format='json').json()
        assert (data['wallet_applied'], data['amount_due']) == ('4000.00', '9000.00')


# ---------------------------------------------------------------------------
# Placing orders
# ---------------------------------------------------------------------------
class TestPlaceOrder:
    def test_delivery_order_snapshot_stock_and_payment(self, auth_client, delivery, pesapal):
        add_submit(pesapal, tracking_id='trk-1')
        shirt = ProductFactory(title='Shirt', price=Decimal('18000'))
        size = ProductVariantFactory(product=shirt, name='Size 10', stock=5)
        book = ProductFactory(title='Book', price=Decimal('5000'), stock=4)
        fill_cart(auth_client.user, (shirt, 2, size), (book, 1))
        response = place(auth_client, delivery, notes='Gate B', **{'address': {
            **delivery['address'], 'save': True, 'label': 'Home'}})
        assert response.status_code == 201, response.json()
        body = response.json()
        assert body['redirect_url'] and body['total'] == '44000.00' and body['amount_due'] == '44000.00'
        order = Order.objects.get(code=body['order_code'])
        assert order.status == Order.PENDING_PAYMENT and order.stock_held
        assert (order.subtotal, order.delivery_fee, order.total_price) == (41000, 3000, 44000)
        assert (order.delivery_place, order.recipient_name, order.address_line, order.notes) == \
            ('Test zone', 'Test Buyer', 'Plot 1, Kampala Road', 'Gate B')
        assert order.hold_expires_at > timezone.now()
        assert order.items.get(product=shirt).title == 'Shirt' and order.items.get(product=shirt).variant_name == 'Size 10'
        size.refresh_from_db()
        book.refresh_from_db()
        assert (size.stock, book.stock) == (3, 3)
        assert order.transaction.amount == 44000 and list(order.payment_attempts.all()) == [order.transaction]
        assert order.events.get().note == 'Order placed.'
        address = Address.objects.get(user=auth_client.user)
        assert address.is_default and address.label == 'Home'
        # The items stay in the cart until the payment completes.
        assert CartItem.objects.filter(cart__user=auth_client.user).count() == 2

    def test_own_held_stock_does_not_show_as_sold_out(self, auth_client, delivery, pesapal):
        add_submit(pesapal)
        book = ProductFactory(stock=2)
        fill_cart(auth_client.user, (book, 2))
        place(auth_client, delivery)
        book.refresh_from_db()
        assert book.stock == 0
        cart = auth_client.get('/api/v1/shop/cart/').json()
        assert cart['items'][0]['status'] == 'ok' and cart['can_checkout'] is True

    def test_saved_address_must_be_own_and_zone_active(self, auth_client, delivery):
        fill_cart(auth_client.user, (ProductFactory(), 1))
        theirs = Address.objects.create(user=UserFactory(), recipient_name='X', phone='0772000000',
                                        zone=delivery['zone'], address_line='Y')
        response = auth_client.post(CHECKOUT, {'delivery_method': 'DELIVERY', 'address_id': theirs.pk},
                                    format='json')
        assert response.status_code == 400 and 'address_id' in response.json()['fields']
        mine = Address.objects.create(user=auth_client.user, recipient_name='X', phone='0772000000',
                                      zone=delivery['zone'], address_line='Y')
        delivery['zone'].is_active = False
        delivery['zone'].save()
        response = auth_client.post(CHECKOUT, {'delivery_method': 'DELIVERY', 'address_id': mine.pk},
                                    format='json')
        assert response.json()['fields']['address_id'].startswith('We no longer deliver')
        assert not Order.objects.exists()

    def test_stock_shortage_refuses_everything(self, user):
        a, b = ProductFactory(stock=5), ProductFactory(stock=1)
        lines = [{'product': a, 'variant': None, 'quantity': 2, 'title': 'A'},
                 {'product': b, 'variant': None, 'quantity': 2, 'title': 'B'}]
        with pytest.raises(order_service.StockShortage):
            order_service.take_stock(lines)
        a.refresh_from_db()
        assert a.stock == 5

    def test_gateway_down_keeps_order_for_pay_now(self, auth_client, delivery):
        fill_cart(auth_client.user, (ProductFactory(), 1))
        response = place(auth_client, delivery)  # no PesaPal mock: the submit fails
        assert response.status_code == 502 and response.json()['code'] == 'gateway_unavailable'
        assert Order.objects.get(code=response.json()['order_code']).status == Order.PENDING_PAYMENT

    def test_new_checkout_replaces_unpaid_order(self, auth_client, delivery, pesapal):
        add_submit(pesapal)
        book = ProductFactory(stock=5)
        fill_cart(auth_client.user, (book, 2))
        first = place(auth_client, delivery).json()['order_code']
        add_status(pesapal, 'INVALID')  # the first attempt was never paid
        add_submit(pesapal, tracking_id='trk-2')
        second = place(auth_client, delivery).json()['order_code']
        old = Order.objects.get(code=first)
        assert old.status == Order.CANCELLED and old.cancel_reason == 'Replaced by a newer checkout.'
        book.refresh_from_db()
        assert book.stock == 3  # held once, by the new order
        assert Order.objects.get(code=second).status == Order.PENDING_PAYMENT

    def test_earlier_order_paid_meanwhile_is_reported(self, auth_client, delivery, pesapal):
        add_submit(pesapal)
        fill_cart(auth_client.user, (ProductFactory(), 1))
        first = place(auth_client, delivery).json()['order_code']
        fill_cart(auth_client.user, (ProductFactory(), 1))
        add_status(pesapal, 'COMPLETED')
        response = place(auth_client, delivery)
        assert response.status_code == 409 and response.json()['order_code'] == first
        assert Order.objects.get(code=first).status == Order.PAID
        assert Order.objects.count() == 1


# ---------------------------------------------------------------------------
# Wallet
# ---------------------------------------------------------------------------
class TestWallet:
    def test_wallet_pays_in_full(self, auth_client, delivery):
        book = ProductFactory(price=Decimal('10000'))
        fill_cart(auth_client.user, (book, 1), (ProductFactory(), 1))
        fund(auth_client.user, 50000)
        response = place(auth_client, delivery, use_wallet=True)
        assert response.status_code == 201, response.json()
        body = response.json()
        assert body['redirect_url'] is None and body['status'] == Order.PAID and body['amount_due'] == '0.00'
        order = Order.objects.get(code=body['order_code'])
        assert order.wallet_applied == 23000 and order.transaction.payment_method == 'WALLET'
        assert Wallet.objects.get(user=auth_client.user).balance == 27000
        assert not CartItem.objects.filter(cart__user=auth_client.user).exists()

    def test_partial_wallet_then_pesapal(self, auth_client, delivery, pesapal):
        add_submit(pesapal)
        fill_cart(auth_client.user, (ProductFactory(price=Decimal('10000')), 1))
        fund(auth_client.user, 4000)
        body = place(auth_client, delivery, use_wallet=True).json()
        order = Order.objects.get(code=body['order_code'])
        assert body['wallet_applied'] == '4000.00' and order.transaction.amount == 9000
        assert Wallet.objects.get(user=auth_client.user).balance == 0
        add_status(pesapal, 'COMPLETED')
        PaymentSettler().reconcile(order.transaction)
        order.refresh_from_db()
        assert order.status == Order.PAID
        rows = receipt_lines(order.transaction)
        assert ('Paid from your EduMerc wallet', 1, Decimal('-4000'), Decimal('-4000')) in rows
        assert sum(r[3] for r in rows) == order.transaction.amount

    def test_cancel_returns_wallet_part_and_stock(self, auth_client, delivery, pesapal):
        add_submit(pesapal)
        book = ProductFactory(stock=3, price=Decimal('10000'))
        fill_cart(auth_client.user, (book, 2))
        fund(auth_client.user, 5000)
        code = place(auth_client, delivery, use_wallet=True).json()['order_code']
        add_status(pesapal, 'INVALID')
        response = auth_client.post(f'{ORDERS}{code}/cancel/')
        assert response.status_code == 200 and response.json()['status'] == Order.CANCELLED
        book.refresh_from_db()
        assert book.stock == 3 and Wallet.objects.get(user=auth_client.user).balance == 5000
        assert [e['label'] for e in response.json()['events']] == ['Order placed', 'Cancelled']


# ---------------------------------------------------------------------------
# Paying later, expiry, late payments
# ---------------------------------------------------------------------------
class TestPayLater:
    def make(self, client, delivery, pesapal, stock=5, tracking_id='trk-a'):
        add_submit(pesapal, tracking_id=tracking_id)
        book = ProductFactory(stock=stock, price=Decimal('10000'))
        fill_cart(client.user, (book, 2))
        code = place(client, delivery).json()['order_code']
        return Order.objects.get(code=code), book

    def test_pay_by_code_starts_new_attempt(self, auth_client, delivery, pesapal):
        order, _ = self.make(auth_client, delivery, pesapal)
        add_status(pesapal, 'INVALID')
        add_submit(pesapal, tracking_id='trk-b')
        response = auth_client.post(f'{ORDERS}{order.code}/pay/')
        assert response.status_code == 200 and response.json()['redirect_url']
        order.refresh_from_db()
        assert order.payment_attempts.count() == 2 and order.transaction.order_tracking_id == 'trk-b'

    def test_pay_rest_with_wallet(self, auth_client, delivery, pesapal):
        order, _ = self.make(auth_client, delivery, pesapal)
        add_status(pesapal, 'INVALID')
        fund(auth_client.user, 30000)
        response = auth_client.post(f'{ORDERS}{order.code}/pay/', {'use_wallet': True}, format='json')
        assert response.status_code == 200 and response.json()['status'] == Order.PAID
        assert Wallet.objects.get(user=auth_client.user).balance == 7000

    def test_expired_hold_cancels_and_releases(self, auth_client, delivery, pesapal):
        order, book = self.make(auth_client, delivery, pesapal)
        Order.objects.filter(pk=order.pk).update(hold_expires_at=timezone.now() - timedelta(minutes=1))
        add_status(pesapal, 'INVALID')
        response = auth_client.post(f'{ORDERS}{order.code}/pay/')
        assert response.status_code == 410 and response.json()['code'] == 'expired'
        book.refresh_from_db()
        assert book.stock == 5

    def test_sweep_cancels_unpaid_and_keeps_paid(self, auth_client, delivery, pesapal):
        order, book = self.make(auth_client, delivery, pesapal)
        Order.objects.filter(pk=order.pk).update(hold_expires_at=timezone.now() - timedelta(minutes=1))
        add_status(pesapal, 'INVALID')
        assert order_service.expire_unpaid_orders() == {'checked': 1, 'paid': 0, 'cancelled': 1}
        order.refresh_from_db()
        assert order.status == Order.CANCELLED and not order.stock_held

        order2, _ = self.make(auth_client, delivery, pesapal, tracking_id='trk-c')
        Order.objects.filter(pk=order2.pk).update(hold_expires_at=timezone.now() - timedelta(minutes=1))
        add_status(pesapal, 'COMPLETED')
        assert order_service.expire_unpaid_orders()['paid'] == 1
        order2.refresh_from_db()
        assert order2.status == Order.PAID

    def test_late_payment_reopens_order(self, auth_client, delivery, pesapal):
        order, book = self.make(auth_client, delivery, pesapal, stock=2)
        order_service.cancel_unpaid(order, reason='Not paid in time.')
        book.refresh_from_db()
        assert book.stock == 2
        book.stock = 1  # someone else bought one meanwhile
        book.save()
        add_status(pesapal, 'COMPLETED')
        PaymentSettler().reconcile(order.transaction)
        order.refresh_from_db()
        assert order.status == Order.PAID and order.needs_attention
        assert 'not enough stock' in order.staff_note
        assert AdminNotification.objects.filter(kind='shop.order_attention').exists()
        assert [e.to_status for e in order.events.all()] == [Order.PENDING_PAYMENT, Order.CANCELLED, Order.PAID]

    def test_second_attempt_also_paid_is_flagged(self, auth_client, delivery, pesapal):
        order, _ = self.make(auth_client, delivery, pesapal)
        first = order.transaction
        add_status(pesapal, 'INVALID')
        add_submit(pesapal, tracking_id='trk-b')
        auth_client.post(f'{ORDERS}{order.code}/pay/')
        order.refresh_from_db()
        add_status(pesapal, 'COMPLETED')
        PaymentSettler().reconcile(order.transaction)
        PaymentSettler().reconcile(Transaction.objects.get(pk=first.pk))  # old prompt approved later
        order.refresh_from_db()
        assert order.status == Order.PAID and order.needs_attention and 'Paid twice' in order.staff_note

    def test_failed_attempt_noted_on_timeline(self, auth_client, delivery, pesapal):
        order, _ = self.make(auth_client, delivery, pesapal)
        add_status(pesapal, 'FAILED')
        PaymentSettler().reconcile(order.transaction)
        order.refresh_from_db()
        assert order.status == Order.PENDING_PAYMENT
        assert 'did not go through' in order.events.last().note

    def test_downloads_only_complete_when_paid(self, auth_client, pesapal):
        add_submit(pesapal)
        fill_cart(auth_client.user, (ProductFactory(kind='DIGITAL', track_stock=False), 1))
        body = auth_client.post(CHECKOUT, {}, format='json').json()
        order = Order.objects.get(code=body['order_code'])
        assert order.delivery_method == Order.NO_DELIVERY
        add_status(pesapal, 'COMPLETED')
        PaymentSettler().reconcile(order.transaction)
        order.refresh_from_db()
        assert order.status == Order.COMPLETED and order.items.get().fulfilment_status == 'FULFILLED'


# ---------------------------------------------------------------------------
# Customer order endpoints
# ---------------------------------------------------------------------------
class TestOrderEndpoints:
    def test_list_detail_and_privacy(self, auth_client, delivery, pesapal):
        add_submit(pesapal)
        fill_cart(auth_client.user, (ProductFactory(title='Atlas'), 1))
        code = place(auth_client, delivery).json()['order_code']
        listing = auth_client.get(ORDERS).json()
        assert listing[0]['code'] == code and listing[0]['status_label'] == 'Awaiting payment'
        assert listing[0]['can_pay'] is True and listing[0]['item_count'] == 1
        detail = auth_client.get(f'{ORDERS}{code}/').json()
        assert detail['items'][0]['title'] == 'Atlas' and detail['events'][0]['label'] == 'Order placed'
        assert detail['payments'][0]['status'] == 'PENDING' and detail['recipient_name'] == 'Test Buyer'
        assert auth_client.get(f'{ORDERS}{code.lower()}/').status_code == 200
        other = UserFactory()
        theirs = Order.objects.create(user=other, total_price=1)
        assert auth_client.get(f'{ORDERS}{theirs.code}/').status_code == 404

    def test_cancel_only_unpaid(self, auth_client):
        order = Order.objects.create(user=auth_client.user, total_price=1, status=Order.PAID)
        response = auth_client.post(f'{ORDERS}{order.code}/cancel/')
        assert response.status_code == 400 and response.json()['code'] == 'not_cancellable'

    def test_pay_cancelled_order(self, auth_client):
        order = Order.objects.create(user=auth_client.user, total_price=1, status=Order.CANCELLED)
        assert auth_client.post(f'{ORDERS}{order.code}/pay/').status_code == 410

    def test_reorder(self, auth_client):
        order = Order.objects.create(user=auth_client.user, total_price=1, status=Order.CANCELLED)
        ok = ProductFactory()
        gone = ProductFactory(is_active=False)
        OrderItem.objects.create(order=order, product=ok, quantity=2, price=ok.price)
        OrderItem.objects.create(order=order, product=gone, quantity=1, price=gone.price, title='Old book')
        data = auth_client.post(f'{ORDERS}{order.code}/reorder/').json()
        assert data['cart']['item_count'] == 2 and data['skipped'][0]['title'] == 'Old book'
        # Asking again doesn't pile more on top of what is already in the cart.
        data = auth_client.post(f'{ORDERS}{order.code}/reorder/').json()
        assert data['cart']['item_count'] == 2


class TestAddresses:
    def test_crud_and_default(self, auth_client, delivery):
        zone = delivery['zone']
        first = auth_client.post(ADDRESSES, {'recipient_name': 'A', 'phone': '0772000000', 'zone': zone.pk,
                                             'address_line': 'X'}).json()
        assert first['is_default'] is True and first['zone_name'] == 'Test zone'
        second = auth_client.post(ADDRESSES, {'recipient_name': 'B', 'phone': '0772000001', 'zone': zone.pk,
                                              'address_line': 'Y', 'is_default': True}).json()
        assert Address.objects.get(pk=first['id']).is_default is False and second['is_default'] is True
        assert auth_client.patch(f'{ADDRESSES}{first["id"]}/', {'landmark': 'Near the church'}).status_code == 200
        assert auth_client.post(ADDRESSES, {'recipient_name': 'C', 'phone': 'abc', 'zone': zone.pk,
                                            'address_line': 'Z'}).status_code == 400
        assert auth_client.delete(f'{ADDRESSES}{first["id"]}/').status_code == 204
        other = Address.objects.create(user=UserFactory(), recipient_name='Q', phone='0772', zone=zone,
                                       address_line='Q')
        assert auth_client.get(f'{ADDRESSES}{other.pk}/').status_code == 404


# ---------------------------------------------------------------------------
# Status rules and the admin
# ---------------------------------------------------------------------------
class TestTransitions:
    def test_allowed_and_refused(self, user):
        order = Order.objects.create(user=user, total_price=1)
        with pytest.raises(order_service.OrderError):
            order_service.transition(order, Order.DELIVERED)
        for step in (Order.PAID, Order.PROCESSING, Order.OUT_FOR_DELIVERY, Order.PROCESSING, Order.OUT_FOR_DELIVERY,
                     Order.DELIVERED, Order.COMPLETED):
            order_service.transition(order, step, actor_type='staff')
        assert order.paid_at and order.delivered_at and order.completed_at
        assert OrderStatusEvent.objects.filter(order=order).count() == 7
        with pytest.raises(order_service.OrderError):
            order_service.transition(order, Order.CANCELLED)


class TestOrderAdmin:
    def test_pages_and_move(self, admin_client, admin_user, delivery):
        user = UserFactory()
        order = Order.objects.create(user=user, total_price=Decimal('5000'), status=Order.PAID,
                                     delivery_method=Order.DELIVERY, delivery_place='Test zone')
        OrderItem.objects.create(order=order, product=ProductFactory(), quantity=1, price=5000, title='Book')
        assert admin_client.get(reverse('admin:edushop_order_changelist')).status_code == 200
        page = admin_client.get(reverse('admin:edushop_order_change', args=[order.pk]))
        assert page.status_code == 200 and b'Mark as being prepared' in page.content
        assert b'Mark as ready for pickup' not in page.content  # home delivery, not pickup
        response = admin_client.post(reverse('admin:edushop_order_move', args=[order.pk]),
                                     {'to': Order.PROCESSING, 'note': 'Packing now'})
        assert response.status_code == 302
        order.refresh_from_db()
        event = order.events.last()
        assert order.status == Order.PROCESSING and event.actor == admin_user and event.note == 'Packing now'
        admin_client.post(reverse('admin:edushop_order_move', args=[order.pk]), {'to': Order.COMPLETED})
        order.refresh_from_db()
        assert order.status == Order.PROCESSING  # not allowed straight from being prepared

    def test_cancel_button_message(self, admin_client, pesapal):
        order = Order.objects.create(user=UserFactory(), total_price=1)
        response = admin_client.post(reverse('admin:edushop_order_move', args=[order.pk]),
                                     {'to': Order.CANCELLED}, follow=True)
        assert 'is now &quot;Cancelled&quot;' in response.content.decode()

    def test_bulk_action_and_cancel_unpaid(self, admin_client, pesapal):
        user = UserFactory()
        paid = Order.objects.create(user=user, total_price=1, status=Order.PAID)
        unpaid = Order.objects.create(user=user, total_price=1)
        url = reverse('admin:edushop_order_changelist')
        admin_client.post(url, {'action': 'mark_processing', '_selected_action': [paid.pk, unpaid.pk]})
        paid.refresh_from_db()
        unpaid.refresh_from_db()
        assert paid.status == Order.PROCESSING and unpaid.status == Order.PENDING_PAYMENT
        admin_client.post(url, {'action': 'cancel_unpaid', '_selected_action': [paid.pk, unpaid.pk]})
        paid.refresh_from_db()
        unpaid.refresh_from_db()
        assert paid.status == Order.PROCESSING and unpaid.status == Order.CANCELLED

    def test_delivery_admin_crud_and_settings(self, admin_client):
        add = admin_client.post(reverse('admin:edushop_deliveryzone_add'),
                                {'name': 'Wakiso', 'fee': '7000', 'eta': '2 days', 'position': 1, 'is_active': 'on'})
        assert add.status_code == 302 and DeliveryZone.objects.get(name='Wakiso').fee == 7000
        settings_url = reverse('admin:edushop_shopsettings_changelist')
        assert admin_client.get(settings_url).status_code == 302
        change = reverse('admin:edushop_shopsettings_change', args=[1])
        response = admin_client.post(change, {'school_delivery_enabled': 'on', 'school_delivery_fee': '2500',
                                              'school_delivery_eta': '5 school days', 'order_hold_minutes': 90})
        assert response.status_code == 302
        assert ShopSettings.load().school_delivery_enabled and ShopSettings.load().order_hold_minutes == 90
        assert admin_client.get(reverse('admin:edushop_pickuppoint_add')).status_code == 200
        assert admin_client.get(reverse('admin:edushop_address_changelist')).status_code == 200


def test_product_kind_constant():
    assert Product.KIND_DIGITAL == 'DIGITAL'
