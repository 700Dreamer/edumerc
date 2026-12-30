from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.core import mail
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from edupedia.models import School
from edushop import engagement, refunds
from edushop import orders as order_service
from edushop.models import (
    Booklist, BooklistReminder, Cart, CartItem, Category, Coupon, Order, Product, ProductReview, StockAlert, TermDate,
)
from notifications.consent import make_token
from notifications.models import EmailLog
from tests.factories import CategoryFactory, ProductFactory, ProductVariantFactory, UserFactory
from tests.test_order_emails import logs, paid_order, staff_inbox  # noqa: F401  (fixture)
from tests.test_orders import fill_cart, fund, place

pytestmark = pytest.mark.django_db
CART = '/api/v1/shop/cart/'
QUOTE = '/api/v1/shop/checkout/quote/'


def opt_in(user, on=True):
    user.profile.marketing_opt_in = on
    user.profile.save()


def deliver(order, staff=None):
    staff = staff or UserFactory(is_staff=True)
    for status in (Order.PROCESSING, Order.OUT_FOR_DELIVERY, Order.DELIVERED):
        order_service.transition(order, status, actor=staff, actor_type='staff')
    order.refresh_from_db()
    return order


# ---------------------------------------------------------------------------
# Coupons
# ---------------------------------------------------------------------------
class TestCoupons:
    def apply(self, client, code):
        return client.post(CART + 'coupon/', {'code': code}, format='json')

    def test_percentage_code_in_cart_quote_and_order(self, auth_client, delivery, pesapal):
        Coupon.objects.create(code='term1', kind=Coupon.PERCENT, value=10)
        fill_cart(auth_client.user, (ProductFactory(price=Decimal('15000'), stock=10), 2))
        response = self.apply(auth_client, ' Term1 ')
        assert response.status_code == 200, response.content
        cart = response.json()
        assert cart['coupon']['code'] == 'TERM1' and cart['coupon']['valid'] is True
        assert cart['discount_total'] == '3000.00' and cart['total'] == '27000.00'
        assert response.json()['message'] == 'TERM1 applied: 10% off.'

        quote = auth_client.post(QUOTE, {k: v for k, v in delivery.items() if k != 'zone'}, format='json').json()
        assert quote['discount_total'] == '3000.00' and quote['total'] == '30000.00'  # 27,000 + 3,000 delivery

        from tests.pesapal_mock import add_submit
        add_submit(pesapal, tracking_id='trk-coupon')
        order = Order.objects.get(code=place(auth_client, delivery).json()['order_code'])
        assert order.coupon.code == 'TERM1' and order.coupon_code == 'TERM1'
        assert order.discount_total == Decimal('3000') and order.total_price == Decimal('30000')
        assert sum(item.discount for item in order.items.all()) == Decimal('3000')

    def test_explains_why_a_code_does_not_work(self, auth_client):
        fill_cart(auth_client.user, (ProductFactory(price=Decimal('5000'), stock=10), 1))
        assert self.apply(auth_client, 'NOPE').json()['code'] == 'coupon_unknown'
        Coupon.objects.create(code='BIG', kind=Coupon.FIXED, value=2000, min_subtotal=20000)
        error = self.apply(auth_client, 'big').json()
        assert error['error'] == 'Spend UGX 20,000 or more to use BIG (UGX 15,000 to go).'
        Coupon.objects.create(code='OLD', value=5, ends_at=timezone.now() - timedelta(days=1))
        assert self.apply(auth_client, 'OLD').json()['code'] == 'coupon_expired'
        Coupon.objects.create(code='SOON', value=5, starts_at=timezone.now() + timedelta(days=2))
        assert self.apply(auth_client, 'SOON').json()['code'] == 'coupon_not_started'
        Coupon.objects.create(code='OFF', value=5, is_active=False)
        assert self.apply(auth_client, 'OFF').json()['code'] == 'coupon_unknown'
        assert Cart.objects.get(user=auth_client.user).coupon_code == ''

    def test_category_code_only_discounts_that_category(self, auth_client):
        stationery = CategoryFactory(name='Stationery')
        pens = CategoryFactory(name='Pens', parent=stationery)
        coupon = Coupon.objects.create(code='PENS', kind=Coupon.PERCENT, value=50)
        coupon.categories.add(stationery)
        fill_cart(auth_client.user, (ProductFactory(price=Decimal('2000'), stock=10, category=pens), 1),
                  (ProductFactory(price=Decimal('10000'), stock=10), 1))
        cart = self.apply(auth_client, 'PENS').json()
        assert cart['discount_total'] == '1000.00'  # half of the pen only (sub-category counts)
        coupon.categories.set([CategoryFactory(name='Uniforms')])
        cart = auth_client.get(CART).json()
        assert cart['coupon']['valid'] is False
        assert cart['coupon']['error'] == 'The code PENS is for Uniforms only. Nothing in your cart qualifies.'
        assert cart['discount_total'] == '0.00'

    def test_percentage_cap_and_fixed_never_exceeds_items(self, auth_client):
        fill_cart(auth_client.user, (ProductFactory(price=Decimal('100000'), stock=10), 1))
        Coupon.objects.create(code='CAP', kind=Coupon.PERCENT, value=20, max_discount=5000)
        assert self.apply(auth_client, 'CAP').json()['discount_total'] == '5000.00'
        Coupon.objects.create(code='HUGE', kind=Coupon.FIXED, value=500000)
        assert self.apply(auth_client, 'HUGE').json()['discount_total'] == '100000.00'

    def test_free_delivery_and_school_only(self, auth_client, delivery):
        fill_cart(auth_client.user, (ProductFactory(price=Decimal('10000'), stock=10), 1))
        Coupon.objects.create(code='SHIPFREE', kind=Coupon.FREE_DELIVERY)
        cart = self.apply(auth_client, 'SHIPFREE').json()
        assert cart['discount_total'] == '0.00' and cart['coupon']['note'] == 'Free delivery is applied at checkout.'
        data = {k: v for k, v in delivery.items() if k != 'zone'}
        quote = auth_client.post(QUOTE, data, format='json').json()
        assert quote['delivery_fee'] == '3000.00' and quote['delivery_discount'] == '3000.00'
        assert quote['total'] == '10000.00'

        school = School.objects.create(name='Hill School', slug='hill-school')
        only = Coupon.objects.create(code='HILL', kind=Coupon.PERCENT, value=10)
        only.schools.add(school)
        self.apply(auth_client, 'HILL')
        quote = auth_client.post(QUOTE, data, format='json').json()
        assert quote['can_place'] is False
        assert quote['errors']['coupon'].startswith('The code HILL is only for delivery to Hill School.')

    def test_per_customer_limit_and_first_order(self, auth_client, delivery, pesapal):
        order = paid_order(auth_client, delivery, pesapal)
        Coupon.objects.create(code='WELCOME', value=10, first_order_only=True)
        fill_cart(auth_client.user, (ProductFactory(price=Decimal('5000'), stock=5), 1))
        assert self.apply(auth_client, 'WELCOME').json()['code'] == 'coupon_first_order'
        once = Coupon.objects.create(code='ONCE', value=10, per_customer_limit=1)
        Order.objects.filter(pk=order.pk).update(coupon=once)
        assert self.apply(auth_client, 'ONCE').json()['code'] == 'coupon_already_used'
        Coupon.objects.create(code='TWO', value=10, usage_limit=1, per_customer_limit=None)
        Order.objects.filter(pk=order.pk).update(coupon=Coupon.objects.get(code='TWO'))
        assert self.apply(auth_client, 'TWO').json()['code'] == 'coupon_used_up'

    def test_code_cleared_after_payment_and_refund_gives_back_what_was_paid(self, auth_client, delivery, pesapal,
                                                                           staff_user):
        Coupon.objects.create(code='HALF', kind=Coupon.PERCENT, value=50)
        product = ProductFactory(price=Decimal('10000'), stock=20)
        cart = fill_cart(auth_client.user)
        Cart.objects.filter(pk=cart.pk).update(coupon_code='HALF')
        order = paid_order(auth_client, delivery, pesapal, product=product)
        assert order.total_price == Decimal('13000')  # 2 × 10,000 − 50% + 3,000 delivery
        assert Cart.objects.get(user=auth_client.user).coupon_code == ''
        item = order.items.get()
        refund = refunds.start_by_staff(order, staff_user, lines=[{'item': item.pk, 'quantity': 1}],
                                        include_delivery=False)
        assert refund.amount == Decimal('5000')  # one unit at the price actually paid
        assert 'Discount (HALF)' in logs('customer.order_confirmed')[0].body_text

    def test_quote_rejects_a_code_that_stopped_working(self, auth_client, delivery):
        coupon = Coupon.objects.create(code='GONE', value=10)
        fill_cart(auth_client.user, (ProductFactory(price=Decimal('10000'), stock=5), 1))
        self.apply(auth_client, 'GONE')
        coupon.is_active = False
        coupon.save()
        response = place(auth_client, delivery)
        assert response.status_code == 400 and 'coupon' in response.json()['fields']
        assert not Order.objects.exists()


# ---------------------------------------------------------------------------
# Reviews
# ---------------------------------------------------------------------------
class TestReviews:
    def url(self, product):
        return f'/api/v1/shop/products/{product.slug}/reviews/'

    def test_only_after_delivery_then_moderated(self, auth_client, delivery, pesapal):
        order = paid_order(auth_client, delivery, pesapal)
        product = order.items.get().product
        detail = auth_client.get(f'/api/v1/shop/products/{product.slug}/').json()
        assert detail['reviews']['can_review'] is False
        assert detail['reviews']['blocked_reason'] == 'You can review this once your order has been delivered.'
        assert auth_client.post(self.url(product), {'rating': 5}, format='json').status_code == 403

        deliver(order)
        response = auth_client.post(self.url(product), {'rating': 4, 'title': 'Good', 'body': 'Runs small.'},
                                    format='json')
        assert response.status_code == 201, response.content
        assert response.json()['message'].startswith('Thank you!')
        review = ProductReview.objects.get()
        assert review.status == ProductReview.PENDING and review.order_item == order.items.get()
        assert auth_client.get(self.url(product)).json()['count'] == 0  # not public yet

        engagement.moderate(review, ProductReview.APPROVED)
        product.refresh_from_db()
        assert product.rating_count == 1 and product.rating_avg == Decimal('4.00')
        listed = auth_client.get(self.url(product)).json()['results']
        assert listed[0]['verified'] is True and listed[0]['title'] == 'Good'
        detail = auth_client.get(f'/api/v1/shop/products/{product.slug}/').json()
        assert detail['rating_avg'] == '4.00' and detail['reviews']['distribution']['4'] == 1
        assert detail['reviews']['mine']['status'] == 'APPROVED'

        # Editing goes back to moderation and leaves the published rating
        auth_client.post(self.url(product), {'rating': 1}, format='json')
        product.refresh_from_db()
        assert product.rating_count == 0 and ProductReview.objects.count() == 1

    def test_validation_and_author_name(self, auth_client, delivery, pesapal):
        order = deliver(paid_order(auth_client, delivery, pesapal))
        product = order.items.get().product
        assert auth_client.post(self.url(product), {'rating': 6}, format='json').json()['code'] == 'rating_required'
        assert auth_client.post(self.url(product), {'rating': 3, 'body': 'x' * 2001},
                                format='json').json()['code'] == 'too_long'
        auth_client.user.first_name, auth_client.user.last_name = 'Sarah', 'Namubiru'
        auth_client.user.save()
        auth_client.post(self.url(product), {'rating': 5}, format='json')
        assert auth_client.get(f'/api/v1/shop/products/{product.slug}/').json()['reviews']['mine']['author'] == \
            'Sarah N.'

    def test_staff_reply_emails_the_customer(self, auth_client, delivery, pesapal):
        order = deliver(paid_order(auth_client, delivery, pesapal))
        product = order.items.get().product
        auth_client.post(self.url(product), {'rating': 5, 'title': 'Great'}, format='json')
        review = ProductReview.objects.get()
        engagement.moderate(review, ProductReview.APPROVED)
        engagement.reply(review, 'Thank you for the kind words.')
        email = logs('customer.review_replied')[0]
        assert email.subject == f'We replied to your review of {product.title}'
        assert 'Thank you for the kind words.' in email.body_text
        assert self.client_reply(auth_client, product) == 'Thank you for the kind words.'

    @staticmethod
    def client_reply(client, product):
        return client.get(f'/api/v1/shop/products/{product.slug}/reviews/').json()['results'][0]['staff_reply']

    def test_review_request_needs_consent_and_is_sent_once(self, auth_client, delivery, pesapal,
                                                            django_capture_on_commit_callbacks):
        order = deliver(paid_order(auth_client, delivery, pesapal))
        Order.objects.filter(pk=order.pk).update(delivered_at=timezone.now() - timedelta(days=4))
        engagement.send_review_requests()
        assert logs('customer.review_request') == []  # no consent
        opt_in(auth_client.user)
        with django_capture_on_commit_callbacks(execute=True):
            engagement.send_review_requests()
        engagement.send_review_requests()
        sent = logs('customer.review_request')
        assert len(sent) == 1
        assert 'Unsubscribe' in sent[0].body_text and sent[0].meta['list_unsubscribe'].startswith('http')
        message = mail.outbox[-1]
        assert message.extra_headers['List-Unsubscribe-Post'] == 'List-Unsubscribe=One-Click'


# ---------------------------------------------------------------------------
# Back in stock
# ---------------------------------------------------------------------------
class TestBackInStock:
    def test_ask_then_email_when_size_restocked(self, auth_client, django_capture_on_commit_callbacks):
        product = ProductFactory(price=Decimal('18000'))
        size = ProductVariantFactory(product=product, name='Size 10', stock=0)
        ProductVariantFactory(product=product, name='Size 12', stock=4)
        url = f'/api/v1/shop/products/{product.slug}/stock-alert/'
        assert auth_client.post(url, {}, format='json').json()['code'] == 'size_required'
        response = auth_client.post(url, {'variant_id': size.pk}, format='json')
        assert response.status_code == 201
        assert response.json()['message'] == f"We'll email {auth_client.user.email} when {product.title} in Size 10 is back."
        assert auth_client.get(f'/api/v1/shop/products/{product.slug}/').json()['stock_alerts'] == [size.pk]

        with django_capture_on_commit_callbacks(execute=True):
            size.stock = 3
            size.save()
        email = logs('customer.back_in_stock')[0]
        assert email.subject == f'{product.title} (Size 10) is back in stock'
        assert 'Only 3 left.' in email.body_text
        assert StockAlert.objects.get().notified_at is not None
        with django_capture_on_commit_callbacks(execute=True):
            size.stock = 0
            size.save()
            size.stock = 5
            size.save()
        assert len(logs('customer.back_in_stock')) == 1  # one email per request

    def test_in_stock_items_and_cancelling(self, auth_client):
        product = ProductFactory(stock=2)
        url = f'/api/v1/shop/products/{product.slug}/stock-alert/'
        assert auth_client.post(url, {}, format='json').json()['code'] == 'in_stock'
        Product.objects.filter(pk=product.pk).update(stock=0)
        auth_client.post(url, {}, format='json')
        assert auth_client.delete(url).json()['stock_alerts'] == []
        assert not StockAlert.objects.exists()

    def test_restock_page_shows_who_is_waiting_and_triggers_emails(self, staff_user,
                                                                   django_capture_on_commit_callbacks):
        product = ProductFactory(stock=0)
        for _ in range(2):
            StockAlert.objects.create(user=UserFactory(), product=product)
        client = Client()
        client.force_login(staff_user)
        page = client.get(reverse('admin:edushop_product_restock'))
        assert page.context['rows'][0]['waiting'] == 2
        with django_capture_on_commit_callbacks(execute=True):
            client.post(reverse('admin:edushop_product_restock'), {f'add_p{product.pk}': '6', 'limit': '5'})
        assert len(logs('customer.back_in_stock')) == 2


# ---------------------------------------------------------------------------
# Booklist reminders
# ---------------------------------------------------------------------------
class TestBooklistReminders:
    def test_sign_up_and_reminder_two_weeks_before_term(self, auth_client):
        school = School.objects.create(name='Hill School', slug='hill-school')
        Booklist.objects.create(school=school, title='P.5 requirements', term='1', year=2027)
        TermDate.objects.create(name='Term 1 2027', starts_on=date(2027, 2, 2))
        response = auth_client.post('/api/v1/shop/booklist-reminders/', {'school': 'hill-school'}, format='json')
        assert response.json()['on'] is True and response.json()['next_term']['name'] == 'Term 1 2027'

        engagement.send_booklist_reminders(today=date(2027, 1, 10))
        assert logs('customer.booklist_reminder') == []  # too early
        engagement.send_booklist_reminders(today=date(2027, 1, 20))
        engagement.send_booklist_reminders(today=date(2027, 1, 25))
        sent = logs('customer.booklist_reminder')
        assert len(sent) == 1
        assert sent[0].subject == "Term 1 2027 starts 2 Feb 2027: Hill School's booklists are ready"
        assert 'P.5 requirements' in sent[0].body_text and 'Stop these reminders' in sent[0].body_text
        assert BooklistReminder.objects.get().last_term.name == 'Term 1 2027'

        auth_client.post('/api/v1/shop/booklist-reminders/', {'school': school.pk, 'on': False}, format='json')
        assert not BooklistReminder.objects.exists()


# ---------------------------------------------------------------------------
# Cart reminders and consent
# ---------------------------------------------------------------------------
class TestCartReminderAndConsent:
    def stale_cart(self, user, hours=30):
        cart = fill_cart(user, (ProductFactory(price=Decimal('9000'), stock=3), 2))
        Cart.objects.filter(pk=cart.pk).update(updated_at=timezone.now() - timedelta(hours=hours))
        return cart

    def test_one_reminder_with_consent_only(self, auth_client):
        self.stale_cart(auth_client.user)
        engagement.send_cart_reminders()
        assert logs('customer.cart_reminder') == []
        assert EmailLog.objects.filter(event_key='customer.cart_reminder').count() == 0  # not even skipped
        opt_in(auth_client.user)
        engagement.send_cart_reminders()
        engagement.send_cart_reminders()
        sent = logs('customer.cart_reminder')
        assert len(sent) == 1 and sent[0].subject == 'You left 2 items in your cart'
        assert 'is running low' in sent[0].body_text

    def test_no_reminder_after_ordering_or_when_fresh(self, auth_client):
        opt_in(auth_client.user)
        self.stale_cart(auth_client.user, hours=2)
        engagement.send_cart_reminders()
        assert logs('customer.cart_reminder') == []

    def test_one_click_unsubscribe_and_profile_switch(self, auth_client, api_client):
        user = auth_client.user
        opt_in(user)
        token = make_token(user)
        info = api_client.get(f'/api/v1/auth/unsubscribe/?t={token}').json()
        assert info['subscribed'] is True and '@' in info['email'] and user.email not in info['email']
        assert api_client.post(f'/api/v1/auth/unsubscribe/?t={token}', 'List-Unsubscribe=One-Click',
                               content_type='application/x-www-form-urlencoded').status_code == 200
        user.profile.refresh_from_db()
        assert user.profile.marketing_opt_in is False and user.profile.marketing_opt_in_at is not None
        assert api_client.get('/api/v1/auth/unsubscribe/?t=forged:abc').status_code == 400

        response = auth_client.patch('/api/v1/auth/profile/update/', {'marketing_opt_in': True}, format='json')
        assert response.json()['marketing_opt_in'] is True

    def test_register_can_opt_in(self, api_client):
        api_client.post('/api/v1/auth/register/', {'username': 'mum', 'email': 'mum@example.com',
                                                   'password': 'Strong-pass-123', 'marketing_opt_in': True},
                        format='json')
        from django.contrib.auth import get_user_model
        assert get_user_model().objects.get(email='mum@example.com').profile.marketing_opt_in is True


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------
class TestAdmin:
    @pytest.fixture
    def admin_client(self, staff_user):
        client = Client()
        client.force_login(staff_user)
        return client

    def test_screens_open(self, admin_client, auth_client, delivery, pesapal):
        coupon = Coupon.objects.create(code='TERM1', value=10)
        order = deliver(paid_order(auth_client, delivery, pesapal))
        Order.objects.filter(pk=order.pk).update(coupon=coupon, coupon_code='TERM1', discount_total=2000)
        ProductReview.objects.create(product=order.items.get().product, user=auth_client.user, rating=4)
        for name in ('coupon', 'productreview', 'stockalert', 'termdate', 'booklistreminder'):
            assert admin_client.get(reverse(f'admin:edushop_{name}_changelist')).status_code == 200, name
        page = admin_client.get(reverse('admin:edushop_coupon_change', args=[coupon.pk]))
        assert b'1 paid order' in page.content
        assert b'Reviews to check' in admin_client.get(reverse('admin:index')).content
        report = admin_client.get(reverse('admin:edushop_reports'))
        assert report.context['report']['coupons'][0]['coupon_code'] == 'TERM1'
        csv = admin_client.get(reverse('admin:edushop_reports') + '?export=coupons')
        assert b'TERM1' in csv.content

    def test_publishing_and_replying_in_admin(self, admin_client, auth_client, delivery, pesapal):
        order = deliver(paid_order(auth_client, delivery, pesapal))
        product = order.items.get().product
        review = ProductReview.objects.create(product=product, user=auth_client.user, rating=5,
                                              order_item=order.items.get())
        admin_client.post(reverse('admin:edushop_productreview_changelist'),
                          {'action': 'publish', '_selected_action': [review.pk]})
        product.refresh_from_db()
        assert product.rating_count == 1
        admin_client.post(reverse('admin:edushop_productreview_change', args=[review.pk]),
                          {'status': 'APPROVED', 'moderation_note': '', 'staff_reply': 'Thank you!'})
        review.refresh_from_db()
        assert review.staff_reply == 'Thank you!' and review.replied_at is not None
        assert len(logs('customer.review_replied')) == 1
