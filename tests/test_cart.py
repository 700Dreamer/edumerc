from decimal import Decimal

import pytest

from conftest import checkout_data
from django.db import IntegrityError, transaction

from edushop.models import Cart, CartItem, Order, OrderItem, Wishlist
from payments.services import PaymentSettler
from tests.factories import CategoryFactory, ProductFactory, ProductVariantFactory, TransactionFactory, UserFactory
from tests.pesapal_mock import add_status, add_submit

pytestmark = pytest.mark.django_db

CART = '/api/v1/shop/cart/'
ITEMS = '/api/v1/shop/cart/items/'
LEGACY_ADD = '/api/v1/shop/cart/add_item/'
CHECKOUT = '/api/v1/payments/cart_checkout/initiate/'
WISHLIST = '/api/v1/shop/wishlist/'


def item_url(pk):
    return f'{ITEMS}{pk}/'


def add(client, product, quantity=1, variant=None):
    data = {'product_id': product.pk, 'quantity': quantity}
    if variant is not None:
        data['variant_id'] = variant.pk
    return client.post(ITEMS, data)


def line(cart_json, product):
    return next(i for i in cart_json['items'] if i['product'] == product.pk)


class TestCartRead:
    def test_requires_login(self, api_client):
        assert api_client.get(CART).status_code == 401

    def test_empty_cart_is_one_object(self, auth_client):
        data = auth_client.get(CART).json()
        assert data['items'] == [] and data['total'] == '0.00' and data['item_count'] == 0
        assert data['can_checkout'] is False and data['coupon'] is None

    def test_totals_and_savings(self, auth_client):
        book = ProductFactory(price=Decimal('5000'), compare_at_price=Decimal('7000'))
        shirt = ProductFactory(price=Decimal('18000'))
        big = ProductVariantFactory(product=shirt, price_override=Decimal('22000'))
        add(auth_client, book, 3)
        data = add(auth_client, shirt, 2, big).json()
        assert data['subtotal'] == '59000.00' and data['total'] == '59000.00'
        assert data['savings'] == '6000.00'
        assert data['item_count'] == 5 and data['line_count'] == 2
        assert line(data, shirt)['line_total'] == '44000.00'
        assert data['can_checkout'] is True and data['warnings'] == []

    def test_only_own_cart(self, auth_client):
        other = UserFactory()
        theirs = CartItem.objects.create(cart=Cart.objects.create(user=other), product=ProductFactory())
        assert auth_client.patch(item_url(theirs.pk), {'quantity': 3}).status_code == 404
        assert auth_client.delete(item_url(theirs.pk)).status_code == 404
        assert CartItem.objects.get(pk=theirs.pk).quantity == 1


class TestCartChanges:
    def test_add_merges_same_line(self, auth_client):
        book = ProductFactory()
        assert add(auth_client, book, 2).status_code == 201
        data = add(auth_client, book, 1).json()
        assert data['line_count'] == 1 and line(data, book)['quantity'] == 3

    def test_legacy_add_still_works(self, auth_client):
        book = ProductFactory()
        response = auth_client.post(LEGACY_ADD, {'product_id': book.pk, 'quantity': 2})
        assert response.status_code == 200 and response.json()['item_count'] == 2

    @pytest.mark.parametrize('quantity', [0, -1, 'abc', 100])
    def test_bad_quantity(self, auth_client, quantity):
        response = add(auth_client, ProductFactory(track_stock=False), quantity)
        assert response.status_code == 400 and response.json()['code'] == 'invalid_quantity'

    def test_add_respects_stock_including_what_is_in_cart(self, auth_client):
        book = ProductFactory(stock=3)
        add(auth_client, book, 2)
        response = add(auth_client, book, 2)
        assert response.status_code == 400
        assert response.json() == {'error': 'Only 3 left in stock.', 'code': 'insufficient_stock', 'available': 3}

    def test_set_quantity(self, auth_client):
        book = ProductFactory(stock=5)
        item_id = add(auth_client, book).json()['added_item']
        data = auth_client.patch(item_url(item_id), {'quantity': 4}).json()
        assert line(data, book)['quantity'] == 4 and data['total'] == '40000.00'
        too_many = auth_client.patch(item_url(item_id), {'quantity': 6})
        assert too_many.status_code == 400 and too_many.json()['available'] == 5
        assert auth_client.patch(item_url(item_id), {'quantity': 0}).status_code == 400

    def test_lowering_is_allowed_when_stock_fell(self, auth_client):
        book = ProductFactory(stock=5)
        item_id = add(auth_client, book, 4).json()['added_item']
        book.stock = 2
        book.save()
        data = auth_client.get(CART).json()
        assert line(data, book)['status'] == 'insufficient_stock' and data['can_checkout'] is False
        assert data['total'] == '40000.00'  # still counted: the customer only needs to lower it
        assert auth_client.patch(item_url(item_id), {'quantity': 3}).status_code == 200
        data = auth_client.patch(item_url(item_id), {'quantity': 2}).json()
        assert line(data, book)['status'] == 'ok' and data['can_checkout'] is True

    def test_remove_and_clear(self, auth_client):
        a, b = ProductFactory(), ProductFactory()
        add(auth_client, a)
        item_id = add(auth_client, b).json()['added_item']
        data = auth_client.delete(item_url(item_id)).json()
        assert [i['product'] for i in data['items']] == [a.pk]
        data = auth_client.delete(CART).json()
        assert data['items'] == [] and CartItem.objects.count() == 0

    def test_unique_line_in_database(self, user):
        cart = Cart.objects.create(user=user)
        book = ProductFactory()
        shirt = ProductFactory()
        size = ProductVariantFactory(product=shirt)
        CartItem.objects.create(cart=cart, product=book)
        CartItem.objects.create(cart=cart, product=shirt, variant=size)
        for kwargs in ({'product': book}, {'product': shirt, 'variant': size}):
            with pytest.raises(IntegrityError), transaction.atomic():
                CartItem.objects.create(cart=cart, **kwargs)


class TestCartWarnings:
    def test_price_change_flagged_then_accepted(self, auth_client):
        book = ProductFactory(price=Decimal('10000'))
        add(auth_client, book)
        book.price = Decimal('12000')
        book.save()
        data = auth_client.get(CART).json()
        row = line(data, book)
        assert row['status'] == 'price_changed' and row['previous_price'] == '10000.00'
        assert row['unit_price'] == '12000.00' and data['total'] == '12000.00'
        assert data['warnings'][0]['code'] == 'price_changed'
        assert data['can_checkout'] is True  # a price change informs, it does not block
        data = auth_client.post(f'{CART}accept-prices/').json()
        assert line(data, book)['status'] == 'ok' and data['warnings'] == []

    def test_size_price_change(self, auth_client):
        shirt = ProductFactory()
        size = ProductVariantFactory(product=shirt, price_override=Decimal('15000'))
        add(auth_client, shirt, 1, size)
        size.price_override = Decimal('14000')
        size.save()
        row = line(auth_client.get(CART).json(), shirt)
        assert row['status'] == 'price_changed' and 'dropped' in row['message']

    def test_hidden_product_size_and_category(self, auth_client):
        category = CategoryFactory()
        book = ProductFactory(category=category)
        shirt = ProductFactory()
        size = ProductVariantFactory(product=shirt)
        add(auth_client, book)
        add(auth_client, shirt, 1, size)
        category.is_active = False
        category.save()
        size.is_active = False
        size.save()
        data = auth_client.get(CART).json()
        assert {i['status'] for i in data['items']} == {'unavailable'}
        assert data['total'] == '0.00' and data['item_count'] == 0 and data['can_checkout'] is False
        assert len(data['warnings']) == 2
        item_id = line(data, book)['id']
        assert auth_client.patch(item_url(item_id), {'quantity': 2}).json()['code'] == 'unavailable'
        assert auth_client.delete(item_url(item_id)).status_code == 200

    def test_out_of_stock(self, auth_client):
        book = ProductFactory(stock=2)
        add(auth_client, book, 2)
        book.stock = 0
        book.save()
        row = line(auth_client.get(CART).json(), book)
        assert row['status'] == 'out_of_stock' and row['max_quantity'] == 0

    def test_download_is_one_copy(self, auth_client):
        ebook = ProductFactory(kind='DIGITAL', track_stock=False)
        add(auth_client, ebook)
        data = add(auth_client, ebook, 3).json()
        row = line(data, ebook)
        assert row['quantity'] == 1 and row['max_quantity'] == 1
        assert auth_client.patch(item_url(row['id']), {'quantity': 2}).json()['code'] == 'invalid_quantity'

    def test_untracked_stock_has_cap(self, auth_client):
        row = line(add(auth_client, ProductFactory(track_stock=False)).json(), CartItem.objects.get().product)
        assert row['available'] is None and row['max_quantity'] == CartItem.MAX_QUANTITY

    def test_profile_carries_the_same_cart(self, auth_client):
        add(auth_client, ProductFactory(), 2)
        profile = auth_client.get('/api/v1/auth/profile/me/').json()
        assert profile['cart']['item_count'] == 2 and profile['cart']['total'] == '20000.00'


class TestCheckoutAndPayment:
    def test_checkout_refuses_empty_cart(self, auth_client):
        response = auth_client.post(CHECKOUT)
        assert response.status_code == 400 and response.json()['code'] == 'empty_cart'

    def test_checkout_detects_price_change_since_page_opened(self, auth_client, pesapal, delivery):
        book = ProductFactory(price=Decimal('10000'))
        add(auth_client, book, 2)
        book.price = Decimal('11000')
        book.save()
        response = auth_client.post(CHECKOUT, checkout_data(delivery, expected_total='23000.00'), format='json')
        assert response.status_code == 409
        assert response.json() == {'error': 'Some prices changed since you opened checkout. Please review your order.',
                                   'code': 'price_changed', 'total': '25000.00'}
        assert not Order.objects.exists()
        add_submit(pesapal)
        ok = auth_client.post(CHECKOUT, checkout_data(delivery, expected_total='25000.00'), format='json')
        assert ok.status_code == 200

    def test_paid_order_takes_only_bought_quantities_out(self, user, pesapal):
        shirt = ProductFactory()
        small, large = ProductVariantFactory(product=shirt), ProductVariantFactory(product=shirt)
        book = ProductFactory()
        cart = Cart.objects.create(user=user)
        CartItem.objects.create(cart=cart, product=shirt, variant=small, quantity=1)
        CartItem.objects.create(cart=cart, product=shirt, variant=large, quantity=1)
        CartItem.objects.create(cart=cart, product=book, quantity=3)
        txn = TransactionFactory(user=user, transaction_type='SHOP')
        order = Order.objects.create(user=user, transaction=txn, total_price=txn.amount)
        OrderItem.objects.create(order=order, product=shirt, variant=small, variant_name=small.name, quantity=1,
                                 price=shirt.price)
        OrderItem.objects.create(order=order, product=book, quantity=2, price=book.price)
        add_status(pesapal, 'COMPLETED')
        PaymentSettler().reconcile(txn)
        remaining = {(i.variant_id, i.quantity) for i in cart.items.all()}
        assert remaining == {(large.pk, 1), (None, 1)}


class TestOrdersLocked:
    def test_customer_cannot_create_or_edit_orders(self, auth_client):
        order = Order.objects.create(user=auth_client.user, total_price=Decimal('5000'), status='Pending')
        add(auth_client, ProductFactory())
        assert auth_client.post('/api/v1/shop/orders/', {}).status_code == 405
        assert auth_client.patch(f'/api/v1/shop/orders/{order.pk}/', {'status': 'Paid'}).status_code == 405
        assert auth_client.delete(f'/api/v1/shop/orders/{order.pk}/').status_code == 405
        order.refresh_from_db()
        assert order.status == 'Pending' and CartItem.objects.count() == 1
        assert auth_client.get('/api/v1/shop/orders/').status_code == 200


class TestWishlist:
    def test_toggle_and_object_shape(self, auth_client):
        book = ProductFactory()
        response = auth_client.post(f'{WISHLIST}toggle/', {'product_id': book.pk})
        assert response.json()['saved'] is True and response.json()['wishlist']['products'] == [book.pk]
        data = auth_client.get(WISHLIST).json()
        assert data['products'] == [book.pk] and data['products_details'][0]['title'] == book.title
        legacy = auth_client.post(f'{WISHLIST}toggle_item/', {'product_id': book.pk}).json()
        assert legacy['saved'] is False and legacy['wishlist']['products'] == []

    def test_hidden_products_cannot_be_added_and_are_not_listed(self, auth_client, user):
        hidden = ProductFactory(is_active=False)
        assert auth_client.post(f'{WISHLIST}toggle/', {'product_id': hidden.pk}).status_code == 400
        book = ProductFactory()
        auth_client.post(f'{WISHLIST}toggle/', {'product_id': book.pk})
        book.is_active = False
        book.save()
        assert auth_client.get(WISHLIST).json()['products'] == []
        # Still stored, so it comes back if the product is shown again; removing it works too.
        assert Wishlist.objects.get(user=user).products.count() == 1
        assert auth_client.post(f'{WISHLIST}toggle/', {'product_id': book.pk}).json()['saved'] is False

    def test_bad_product(self, auth_client):
        assert auth_client.post(f'{WISHLIST}toggle/', {'product_id': 'x'}).status_code == 400
        assert auth_client.put(WISHLIST, {}).status_code == 405


class TestCartAdmin:
    def test_list_and_view_are_read_only(self, admin_client, user):
        cart = Cart.objects.create(user=user)
        CartItem.objects.create(cart=cart, product=ProductFactory(price=Decimal('4000')), quantity=3)
        listing = admin_client.get('/admin/edushop/cart/')
        assert listing.status_code == 200 and b'12,000' in listing.content
        assert admin_client.get(f'/admin/edushop/cart/{cart.pk}/change/').status_code == 200
        assert admin_client.get('/admin/edushop/cart/add/').status_code == 403
