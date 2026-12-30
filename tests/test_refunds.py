from datetime import timedelta
from decimal import Decimal

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from edushop import orders as order_service
from edushop import refunds
from edushop.models import LibraryItem, Order, Product, Refund, ShopSettings
from notifications.models import AdminNotification, EmailLog
from payments.models import Wallet, WalletEntry
from tests.factories import ProductFactory, ProductVariantFactory, UserFactory
from tests.test_order_emails import logs, paid_order, staff_inbox  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db
ORDER = '/api/v1/shop/orders/{}/'


@pytest.fixture
def order(auth_client, delivery, pesapal):
    """A paid delivery order: 2 × UGX 10,000 + UGX 3,000 delivery = UGX 23,000."""
    return paid_order(auth_client, delivery, pesapal, product=ProductFactory(price=Decimal('10000'), stock=20))


def ask(client, order, quantity=1, reason='DAMAGED', details=''):
    item = order.items.first()
    return client.post(ORDER.format(order.code) + 'refund-request/',
                       {'items': [{'item': item.pk, 'quantity': quantity}], 'reason': reason, 'details': details},
                       format='json')


def balance(user):
    return Wallet.for_user(user).balance


class TestCustomerRequest:
    def test_order_page_offers_a_refund(self, auth_client, order):
        ShopSettings.objects.update_or_create(pk=1, defaults={'refund_policy': 'Unworn items within 7 days.'})
        data = auth_client.get(ORDER.format(order.code)).json()
        refund = data['refund']
        assert refund['can_request'] is True and refund['policy'] == 'Unworn items within 7 days.'
        assert refund['items'] == {str(order.items.first().pk): 2}
        assert refund['delivery_fee_back'] is True
        assert {'value': 'WRONG_ITEM', 'label': 'Wrong item or size'} in refund['reasons']

    def test_request_creates_one_open_refund_and_emails(self, auth_client, order, staff_inbox):
        response = ask(auth_client, order, quantity=1, details='The cover is torn.')
        assert response.status_code == 201, response.content
        data = response.json()
        assert data['refund_status'] == 'requested' and data['refund']['can_request'] is False
        assert data['refunds'][0]['status'] == 'REQUESTED' and data['refunds'][0]['amount'] == '10000.00'
        refund = Refund.objects.get()
        assert refund.include_delivery is False  # part of the order only
        email = logs('customer.refund_requested')[0]
        assert email.subject == f"We've received your refund request ({refund.code})"
        assert '2 working days' in email.body_text and 'The cover is torn.' in email.body_text
        assert logs('admin.refund_requested')[0].to == 'ops@example.com'
        assert AdminNotification.objects.filter(kind='admin.refund_requested').exists()
        # Nothing paid yet, and a second request waits for the first.
        assert balance(order.user) == 0
        second = ask(auth_client, order)
        assert second.status_code == 400 and second.json()['code'] == 'not_refundable'

    def test_whole_order_before_delivery_includes_delivery(self, auth_client, order):
        ask(auth_client, order, quantity=2, reason='CHANGED_MIND')
        refund = Refund.objects.get()
        assert refund.include_delivery is True and refund.amount == Decimal('23000')

    def test_validation(self, auth_client, order):
        assert ask(auth_client, order, quantity=3).json()['code'] == 'too_many'
        assert ask(auth_client, order, reason='').json()['code'] == 'reason_required'
        assert ask(auth_client, order, reason='OTHER').json()['code'] == 'details_required'
        assert ask(auth_client, order, quantity=0).json()['code'] == 'invalid_items'

    def test_window_after_delivery(self, auth_client, order, staff_user):
        order_service.transition(order, Order.DELIVERED, actor=staff_user, actor_type='staff')
        Order.objects.filter(pk=order.pk).update(delivered_at=timezone.now() - timedelta(days=8))
        data = auth_client.get(ORDER.format(order.code)).json()['refund']
        assert data['can_request'] is False and 'within 7 days of delivery' in data['blocked_reason']
        assert ask(auth_client, order).status_code == 400

    def test_unpaid_and_other_peoples_orders(self, auth_client, delivery, pesapal, api_client):
        from tests.pesapal_mock import add_submit
        from tests.test_orders import fill_cart, place
        fill_cart(auth_client.user, (ProductFactory(), 1))
        add_submit(pesapal)
        code = place(auth_client, delivery).json()['order_code']
        unpaid = Order.objects.get(code=code)
        assert ask(auth_client, unpaid).status_code == 400
        stranger = UserFactory()
        api_client.force_authenticate(stranger)
        assert ask(api_client, unpaid).status_code == 404

    def test_opened_download_is_not_refundable_online(self, auth_client):
        from tests.test_orders import fill_cart, fund
        product = ProductFactory(kind=Product.KIND_DIGITAL, price=Decimal('5000'), track_stock=False)
        fill_cart(auth_client.user, (product, 1))
        fund(auth_client.user, 5000)
        code = auth_client.post('/api/v1/shop/checkout/', {'use_wallet': True, 'contact_phone': '0772000000'},
                                format='json').json()['order_code']
        order = Order.objects.get(code=code)
        assert auth_client.get(ORDER.format(code)).json()['refund']['can_request'] is True
        LibraryItem.objects.filter(user=auth_client.user).update(download_count=1)
        data = auth_client.get(ORDER.format(code)).json()['refund']
        assert data['can_request'] is False and 'downloaded' in data['blocked_reason']


class TestStaffDecisions:
    def test_wallet_refund_pays_at_once_restocks_and_emails(self, auth_client, order, staff_user):
        product = order.items.first().product
        stock_before = Product.objects.get(pk=product.pk).stock
        ask(auth_client, order, quantity=1)
        refund = refunds.approve(Refund.objects.get(), staff_user, customer_message='Sorry about that.')
        assert refund.status == Refund.COMPLETED and refund.amount == Decimal('10000')
        assert balance(order.user) == Decimal('10000')
        entry = WalletEntry.objects.get(kind='REFUND')
        assert entry.reference == refund.code and refund.wallet_entry == entry
        assert Product.objects.get(pk=product.pk).stock == stock_before + 1
        order.refresh_from_db()
        item = order.items.first()
        assert order.refunded_total == Decimal('10000') and order.status == Order.PAID
        assert item.refunded_quantity == 1 and item.fulfilment_status != 'REFUNDED'
        email = logs('customer.refund_issued')[0]
        assert email.subject == 'UGX 10,000 is back in your EduMerc wallet'
        assert 'Wallet balance' in email.body_text and 'UGX 10,000' in email.body_text
        assert 'Sorry about that.' in email.body_text
        # The order page shows it, and the rest can still be refunded.
        data = auth_client.get(ORDER.format(order.code)).json()
        assert data['refund_status'] == 'partial' and data['refund']['items'] == {str(item.pk): 1}

    def test_full_refund_closes_the_order_once(self, auth_client, order, staff_user):
        ask(auth_client, order, quantity=2, reason='CHANGED_MIND')
        refunds.approve(Refund.objects.get(), staff_user)
        order.refresh_from_db()
        assert order.status == Order.REFUNDED and order.refunded_total == Decimal('23000')
        assert balance(order.user) == Decimal('23000')
        assert 'Every item in this order has now been refunded' in logs('customer.refund_issued')[0].body_text
        # Nothing left: no further refunds, even by staff.
        assert auth_client.get(ORDER.format(order.code)).json()['refund']['can_request'] is False
        with pytest.raises(refunds.OrderError):
            refunds.start_by_staff(order, staff_user, lines=[], include_delivery=True)
        # Still shows a receipt.
        assert auth_client.get(ORDER.format(order.code)).json()['receipt_transaction']

    def test_staff_can_lower_the_amount_and_skip_restock(self, auth_client, order, staff_user):
        product = order.items.first().product
        stock = Product.objects.get(pk=product.pk).stock
        ask(auth_client, order, quantity=1)
        refund = refunds.approve(Refund.objects.get(), staff_user, amount='7000', restock=False)
        assert refund.amount == Decimal('7000') and Product.objects.get(pk=product.pk).stock == stock
        with pytest.raises(refunds.OrderError):
            ask(auth_client, order)  # create another, then try to over-refund
            refunds.approve(Refund.objects.filter(status='REQUESTED').get(), staff_user, amount='99999')

    def test_mobile_money_waits_for_reference(self, auth_client, order, staff_user):
        ask(auth_client, order, quantity=1)
        refund = Refund.objects.get()
        with pytest.raises(refunds.OrderError):
            refunds.approve(refund, staff_user, method=Refund.MOBILE_MONEY)  # needs a number
        refund = refunds.approve(refund, staff_user, method=Refund.MOBILE_MONEY, payout_details='MTN 0772 000 000')
        assert refund.status == Refund.APPROVED and balance(order.user) == 0
        approved = logs('customer.refund_approved')[0]
        assert approved.subject == 'Your refund of UGX 10,000 is approved' and 'MTN 0772 000 000' in approved.body_text
        order.refresh_from_db()
        assert order.refunded_total == 0
        with pytest.raises(refunds.OrderError):
            refunds.mark_paid(refund, staff_user, reference='')
        refund = refunds.mark_paid(refund, staff_user, reference='MP2612ABC')
        assert refund.status == Refund.COMPLETED and balance(order.user) == 0
        issued = logs('customer.refund_issued')[0]
        assert issued.subject == 'Your refund of UGX 10,000 has been sent' and 'MP2612ABC' in issued.body_text
        order.refresh_from_db()
        assert order.refunded_total == Decimal('10000')

    def test_decline(self, auth_client, order, staff_user):
        ask(auth_client, order)
        refund = Refund.objects.get()
        with pytest.raises(refunds.OrderError):
            refunds.decline(refund, staff_user, reason=' ')
        refunds.decline(refund, staff_user, reason='Photos show the item was used.')
        email = logs('customer.refund_declined')[0]
        assert email.subject == f'About your refund request for order {order.code}'
        assert 'Photos show the item was used.' in email.body_text
        assert auth_client.get(ORDER.format(order.code)).json()['refund']['can_request'] is True
        with pytest.raises(refunds.OrderError):
            refunds.approve(refund, staff_user)

    def test_size_and_download_refunds(self, auth_client, delivery, pesapal, staff_user):
        variant = ProductVariantFactory(name='Size 10', stock=5)
        from tests.test_orders import fill_cart
        download = ProductFactory(kind=Product.KIND_DIGITAL, price=Decimal('4000'), track_stock=False)
        fill_cart(auth_client.user, (variant.product, 2, variant), (download, 1))
        from tests.pesapal_mock import add_status, add_submit
        from payments.services import PaymentSettler
        from tests.test_orders import place
        add_submit(pesapal)
        order = Order.objects.get(code=place(auth_client, delivery).json()['order_code'])
        add_status(pesapal, 'COMPLETED')
        PaymentSettler().reconcile(order.transaction, source='ipn')
        variant.refresh_from_db()
        assert variant.stock == 3
        lines = [{'item': i.pk, 'quantity': i.quantity} for i in order.items.all()]
        refund = refunds.start_by_staff(order, staff_user, lines=lines, include_delivery=True)
        refunds.approve(refund, staff_user)
        variant.refresh_from_db()
        assert variant.stock == 5
        assert LibraryItem.objects.get(product=download).revoked_at is not None
        order.refresh_from_db()
        assert order.status == Order.REFUNDED


class TestAdminScreens:
    @pytest.fixture
    def admin_client(self, staff_user):
        client = Client()
        client.force_login(staff_user)
        return client

    def test_order_page_start_refund_then_approve(self, admin_client, auth_client, order):
        page = admin_client.get(reverse('admin:edushop_order_change', args=[order.pk]))
        assert b'Start a refund' in page.content
        response = admin_client.post(reverse('admin:edushop_order_start_refund', args=[order.pk]))
        refund = Refund.objects.get()
        assert response.url == reverse('admin:edushop_refund_change', args=[refund.pk])
        assert refund.requested_by == 'staff' and logs('customer.refund_requested') == []
        page = admin_client.get(response.url)
        assert b'Approve this refund' in page.content and b'Decline' in page.content
        item = order.items.first()
        admin_client.post(reverse('admin:edushop_refund_decide', args=[refund.pk]), {
            'action': 'approve', f'qty_{item.pk}': '1', 'method': 'WALLET', 'restock': 'on',
        })
        refund.refresh_from_db()
        assert refund.status == Refund.COMPLETED and refund.amount == Decimal('10000')
        page = admin_client.get(reverse('admin:edushop_order_change', args=[order.pk]))
        assert refund.code.encode() in page.content

    def test_bank_refund_in_admin(self, admin_client, auth_client, order):
        ask(auth_client, order, quantity=2)
        refund = Refund.objects.get()
        url = reverse('admin:edushop_refund_decide', args=[refund.pk])
        item = order.items.first()
        admin_client.post(url, {'action': 'approve', f'qty_{item.pk}': '2', 'include_delivery': 'on',
                                'method': 'BANK', 'payout_details': 'Stanbic 9030001234567'})
        refund.refresh_from_db()
        assert refund.status == Refund.APPROVED and refund.amount == Decimal('23000')
        assert b'Record the payout' in admin_client.get(reverse('admin:edushop_refund_change',
                                                                args=[refund.pk])).content
        admin_client.post(url, {'action': 'paid', 'reference': 'FT2612000123'})
        refund.refresh_from_db()
        order.refresh_from_db()
        assert refund.status == Refund.COMPLETED and order.status == Order.REFUNDED

    def test_queue_filter(self, admin_client, auth_client, order):
        url = reverse('admin:edushop_order_changelist')
        page = admin_client.get(url).content.decode()
        assert 'To prepare (1)' in page and 'Refund in progress (0)' in page
        assert order.code in admin_client.get(url + '?queue=to_prepare').content.decode()
        assert order.code not in admin_client.get(url + '?queue=refunds').content.decode()
        ask(auth_client, order)
        assert order.code in admin_client.get(url + '?queue=refunds').content.decode()

    def test_restock_page(self, admin_client, settings):
        settings.SHOP_LOW_STOCK_AT = 5
        product = ProductFactory(title='Geometry set', stock=2)
        variant = ProductVariantFactory(name='Size 12', stock=0)
        ProductFactory(title='Plenty', stock=50)
        url = reverse('admin:edushop_product_restock')
        page = admin_client.get(url).content.decode()
        assert 'Geometry set' in page and 'Size 12' in page and 'Plenty' not in page and 'Sold out' in page
        admin_client.post(url, {f'add_p{product.pk}': '10', f'add_v{variant.pk}': '4', 'add_p999999': '3'})
        product.refresh_from_db()
        variant.refresh_from_db()
        assert product.stock == 12 and variant.stock == 4

    def test_reports_and_csv(self, admin_client, auth_client, order, staff_user):
        ask(auth_client, order, quantity=1)
        refunds.approve(Refund.objects.get(), staff_user)
        page = admin_client.get(reverse('admin:edushop_reports') + '?range=7d').content.decode()
        assert 'UGX 23,000' in page and 'UGX 10,000' in page and 'UGX 13,000' in page  # sales, refunds, net
        response = admin_client.get(reverse('admin:edushop_reports') + '?range=7d&export=products')
        assert response['Content-Type'].startswith('text/csv')
        body = response.content.decode()
        assert body.splitlines()[0] == 'Product,Units,Sales (UGX),Units refunded'
        assert ',2,20000,1' in body
        custom = admin_client.get(reverse('admin:edushop_reports') + '?start=2020-01-01&end=2020-01-31')
        assert b'No sales in this period.' in custom.content

    def test_dashboard(self, admin_client, auth_client, order):
        ask(auth_client, order)
        page = admin_client.get(reverse('admin:index')).content.decode()
        assert 'data-testid="admin-dashboard"' in page
        assert 'Paid today' in page and 'UGX 23,000' in page and 'Refund requests' in page
        assert 'Shop reports' in page


def test_reports_by_month_and_wallet_counted_once(staff_user, auth_client, delivery):
    from tests.test_orders import fill_cart, fund
    fill_cart(auth_client.user, (ProductFactory(price=Decimal('10000')), 1))
    fund(auth_client.user, 20000)
    auth_client.post('/api/v1/shop/checkout/', {**{k: v for k, v in delivery.items() if k != 'zone'},
                                               'use_wallet': True, 'contact_phone': '0772000000'}, format='json')
    from edushop import reports as shop_reports
    today = timezone.localdate()
    report = shop_reports.build(today.replace(month=1, day=1), today)
    assert report['monthly'] is True and len(report['days']) == today.month
    assert [row['method'] for row in report['paid_by']] == ['EduMerc wallet']
    assert report['paid_by'][0]['revenue'] == Decimal('13000')
