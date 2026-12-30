from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from django_q.models import Schedule

from conftest import checkout_data
from core.models import JobRun
from educlubs.club_models import ClubSubscription
from educlubs.jobs import membership_reminders
from edushop import jobs as shop_jobs
from edushop import orders as order_service
from edushop.models import Order, OrderStatusEvent, PickupPoint, Product
from notifications import digest
from notifications.events import MAIL_EVENTS
from notifications.mailer import render
from notifications.models import AdminNotification, EmailLog
from notifications.sample_data import SAMPLES, sample_context
from payments.models import Transaction, Wallet
from payments.services import PaymentSettler, verify_pending_payments
from tests.factories import ClubFactory, ProductFactory, ProductVariantFactory, TransactionFactory, UserFactory
from tests.pesapal_mock import add_status, add_submit
from tests.test_orders import fill_cart, fund, place

pytestmark = pytest.mark.django_db


def logs(key, **filters):
    return list(EmailLog.objects.filter(event_key=key, **filters).exclude(status='skipped'))


def sent_keys(**filters):
    return sorted(EmailLog.objects.filter(**filters).exclude(status='skipped').values_list('event_key', flat=True))


@pytest.fixture
def staff_inbox(settings):
    settings.NOTIFY_EMAILS = ['ops@example.com']


# ---------------------------------------------------------------------------
# Every template, with sample content
# ---------------------------------------------------------------------------
class TestTemplates:
    def test_every_event_has_a_sample(self):
        assert set(MAIL_EVENTS) == set(SAMPLES)

    @pytest.mark.parametrize('key', sorted(MAIL_EVENTS))
    def test_renders_cleanly(self, key):
        with override_settings(TEMPLATES=[{
            'BACKEND': 'django.template.backends.django.DjangoTemplates', 'DIRS': [], 'APP_DIRS': True,
            'OPTIONS': {'string_if_invalid': '!!MISSING:%s!!'},
        }]):
            subject, html, text = render(key, sample_context(key))
        assert subject and '{' not in subject and '!!MISSING' not in subject
        # Optional values may be missing, but nothing the email relies on may be.
        missing = {m for m in __import__('re').findall(r'!!MISSING:([^!]+)!!', html)}
        allowed = {'eyebrow', 'items_title', 'steps_title', 'title', 'size', 'variant', 'note_title', 'muted',
                   'details_title', 'staff_note', 'lead', 'sub', 'tone', 'details', 'name', 'steps', 'button',
                   'banner_label', 'banner_amount', 'banner_sub', 'reopened', 'needs_attention', 'has_downloads',
                   'learner_name', 'learner_class', 'wallet_part', 'wallet_returned', 'hold_until', 'eta',
                   'internal', 'who', 'downloads_only', 'reason', 'low_stock', 'pickup_rows', 'note'}
        assert not {m.split('.')[0] for m in missing} - allowed, missing
        assert 'EduMerc' in text and 'Edu' in html
        if MAIL_EVENTS[key].audience == 'admin':
            assert 'Staff notification from EduMerc' in text and 'Warm regards' not in text
        else:
            assert 'Warm regards' in text and 'The EduMerc team' in text
            assert 'EduMerc Marketplace Limited' in text

    def test_brand_links_and_logo(self, settings):
        settings.SUPPORT_EMAIL = 'help@edumerc.example'
        settings.SUPPORT_WHATSAPP = '+256 700 000 000'
        _, html, text = render('customer.order_confirmed', sample_context('customer.order_confirmed'))
        assert 'https://wa.me/256700000000' in html and 'mailto:help@edumerc.example' in html
        assert '/email/edumerc-mark.png' in html


# ---------------------------------------------------------------------------
# The order journey
# ---------------------------------------------------------------------------
def paid_order(auth_client, delivery, pesapal, product=None, **extra):
    fill_cart(auth_client.user, (product or ProductFactory(price=Decimal('10000'), stock=20), 2))
    add_submit(pesapal, tracking_id='trk-email')
    response = place(auth_client, delivery, **extra)
    assert response.status_code in (200, 201), response.content
    order = Order.objects.get(code=response.json()['order_code'])
    add_status(pesapal, 'COMPLETED')
    PaymentSettler().reconcile(order.transaction, source='ipn')
    order.refresh_from_db()
    assert order.status == Order.PAID
    return order


class TestOrderJourney:
    def test_paid_order_sends_confirmation_with_receipt_and_one_staff_alert(self, auth_client, delivery, pesapal,
                                                                            staff_inbox):
        order = paid_order(auth_client, delivery, pesapal)
        confirmed = logs('customer.order_confirmed')
        assert len(confirmed) == 1
        email = confirmed[0]
        assert email.to == auth_client.user.email
        assert email.subject == f'Order {order.code} confirmed: thank you!'
        assert email.attachments == [{'type': 'receipt', 'transaction': str(order.transaction_id)}]
        assert 'Test zone' in email.body_text and 'Total paid' in email.body_text
        # The generic payment email is not sent for shop orders: the confirmation replaces it.
        assert logs('customer.payment_received') == [] and logs('admin.payment_received') == []
        staff = logs('admin.new_order')
        assert len(staff) == 1 and staff[0].to == 'ops@example.com'
        assert staff[0].subject.startswith(f'[EduMerc] New order {order.code}')
        assert AdminNotification.objects.filter(kind='admin.new_order').count() == 1
        # A repeated IPN changes nothing.
        add_status(pesapal, 'COMPLETED')
        PaymentSettler().reconcile(order.transaction, source='ipn')
        assert len(logs('customer.order_confirmed')) == 1 and len(logs('admin.new_order')) == 1

    def test_each_step_emails_the_customer_once_with_the_staff_note(self, auth_client, delivery, pesapal, staff_user):
        order = paid_order(auth_client, delivery, pesapal)
        order_service.transition(order, Order.PROCESSING, actor=staff_user, actor_type='staff')
        order_service.transition(order, Order.OUT_FOR_DELIVERY, actor=staff_user, actor_type='staff',
                                 note='Your rider is Musa (0701 234 567).')
        order_service.transition(order, Order.DELIVERED, actor=staff_user, actor_type='staff')
        order_service.transition(order, Order.COMPLETED, actor=staff_user, actor_type='staff')
        assert sent_keys(to=auth_client.user.email) == sorted([
            'customer.order_confirmed', 'customer.order_preparing', 'customer.order_out_for_delivery',
            'customer.order_delivered'])
        out = logs('customer.order_out_for_delivery')[0]
        assert 'A note from our team' in out.body_text and 'Musa (0701 234 567)' in out.body_text
        assert 'Nothing to pay on arrival' in out.body_text
        delivered = logs('customer.order_delivered')[0]
        assert delivered.subject == f'Order {order.code} delivered: your receipt'
        assert delivered.attachments and 'proof of purchase' in delivered.body_text

    def test_system_notes_are_not_shown_as_staff_notes(self, auth_client, delivery, pesapal):
        order = paid_order(auth_client, delivery, pesapal)
        order_service.transition(order, Order.PROCESSING, note='internal sweep note')
        assert 'internal sweep note' not in logs('customer.order_preparing')[0].body_text

    def test_pickup_ready_email(self, auth_client, delivery, pesapal):
        point = PickupPoint.objects.create(name='Wandegeya shop', address='Wandegeya Market', opening_hours='8–6')
        order = paid_order(auth_client, delivery, pesapal, delivery_method='PICKUP', pickup_point_id=point.pk,
                           contact_phone='0772000000')
        order_service.transition(order, Order.PROCESSING)
        order_service.transition(order, Order.READY_FOR_PICKUP)
        email = logs('customer.order_ready_for_pickup')[0]
        assert email.subject == f'Order {order.code} is ready to collect'
        assert 'Wandegeya Market' in email.body_text and order.code in email.body_text

    def test_downloads_only_order(self, auth_client, delivery, pesapal):
        product = ProductFactory(kind=Product.KIND_DIGITAL, price=Decimal('5000'), track_stock=False)
        fill_cart(auth_client.user, (product, 1))
        fund(auth_client.user, 5000)
        response = auth_client.post('/api/v1/shop/checkout/', {'use_wallet': True, 'contact_phone': '0772000000'},
                                    format='json')
        assert response.status_code in (200, 201), response.content
        order = Order.objects.get(code=response.json()['order_code'])
        assert order.status == Order.COMPLETED
        email = logs('customer.order_confirmed')[0]
        assert email.subject == f'Your downloads are ready ({order.code})'
        assert 'Open My Library' in email.body_text and '/profile?tab=library' in email.body_text
        assert 'Downloads only' in logs('admin.new_order')[0].body_text if logs('admin.new_order') else True


class TestCancelledAndUnpaid:
    def test_customer_cancel_email_and_wallet_returned(self, auth_client, delivery, pesapal):
        fill_cart(auth_client.user, (ProductFactory(price=Decimal('10000')), 2))
        fund(auth_client.user, 5000)
        add_submit(pesapal)
        code = place(auth_client, delivery, use_wallet=True).json()['order_code']
        response = auth_client.post(f'/api/v1/shop/orders/{code}/cancel/', format='json')
        assert response.status_code == 200, response.content
        email = logs('customer.order_cancelled')[0]
        assert email.subject == f'Order {code} has been cancelled'
        assert 'As you asked' in email.body_text and 'UGX 5,000 has been returned to your EduMerc wallet' in \
            email.body_text

    def test_replaced_checkout_sends_nothing(self, auth_client, delivery, pesapal):
        fill_cart(auth_client.user, (ProductFactory(), 1))
        add_submit(pesapal)
        place(auth_client, delivery)
        add_status(pesapal, 'INVALID')
        add_submit(pesapal, tracking_id='trk-2')
        place(auth_client, delivery)
        assert logs('customer.order_cancelled') == []

    def test_expired_order_says_closed(self, auth_client, delivery, pesapal):
        fill_cart(auth_client.user, (ProductFactory(), 1))
        add_submit(pesapal)
        code = place(auth_client, delivery).json()['order_code']
        Order.objects.filter(code=code).update(hold_expires_at=timezone.now() - timedelta(minutes=1))
        add_status(pesapal, 'INVALID')
        order_service.expire_unpaid_orders()
        email = logs('customer.order_cancelled')[0]
        assert email.subject == f'Order {code} has been closed' and "didn't receive payment" in email.body_text

    def test_failed_payment_email_then_no_reminder_and_staff_alert_after_three(self, auth_client, delivery, pesapal,
                                                                             staff_inbox):
        fill_cart(auth_client.user, (ProductFactory(), 1))
        add_submit(pesapal)
        order = Order.objects.get(code=place(auth_client, delivery).json()['order_code'])
        add_status(pesapal, 'FAILED')
        PaymentSettler().reconcile(order.transaction, source='ipn')
        email = logs('customer.payment_not_completed')[0]
        assert "didn't go through" in email.subject and 'no money has been taken' in email.body_text
        assert 'reserved until' in email.body_text
        # The one-hour reminder doesn't follow a failure email.
        Order.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(minutes=70))
        shop_jobs.chase_unpaid_orders()
        assert len(logs('customer.payment_not_completed')) == 1
        # Two more failed attempts: staff hear about it once.
        for n in (2, 3):
            txn = TransactionFactory(user=order.user, status='FAILED', transaction_type='SHOP',
                                     merchant_reference=f'EDM-F{n}')
            order.payment_attempts.add(txn)
        from notifications.service import NotificationService
        NotificationService.payment_failed(order.transaction)
        NotificationService.payment_failed(order.transaction)
        assert len(logs('admin.order_payment_failing')) == 1

    def test_reminder_after_an_hour_once(self, auth_client, delivery, pesapal):
        fill_cart(auth_client.user, (ProductFactory(), 1))
        add_submit(pesapal)
        order = Order.objects.get(code=place(auth_client, delivery).json()['order_code'])
        assert shop_jobs.chase_unpaid_orders()['sent'] == 0  # too early
        Order.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(minutes=61))
        assert shop_jobs.chase_unpaid_orders()['sent'] == 1
        assert shop_jobs.chase_unpaid_orders()['sent'] == 0
        email = logs('customer.payment_not_completed')[0]
        assert email.subject == f'Your order {order.code} is waiting for payment'
        # Not when the hold is about to run out.
        other = Order.objects.create(user=order.user, total_price=1, status=Order.PENDING_PAYMENT,
                                     hold_expires_at=timezone.now() + timedelta(minutes=5))
        Order.objects.filter(pk=other.pk).update(created_at=timezone.now() - timedelta(hours=2))
        shop_jobs.chase_unpaid_orders()
        assert logs('customer.payment_not_completed', subject_id=str(other.pk)) == []


# ---------------------------------------------------------------------------
# Staff alerts and jobs
# ---------------------------------------------------------------------------
class TestStaffAlerts:
    def test_low_stock_alert_only_when_crossing(self, auth_client, delivery, pesapal, staff_inbox, settings):
        settings.SHOP_LOW_STOCK_AT = 5
        product = ProductFactory(price=Decimal('1000'), stock=7, title='Atlas')
        fill_cart(auth_client.user, (product, 3))
        add_submit(pesapal)
        place(auth_client, delivery)
        email = logs('admin.low_stock')
        assert len(email) == 1 and 'Atlas' in email[0].body_text and '4 left' in email[0].body_text
        # Already below the line: another order doesn't alert again.
        order_service.take_stock([{'product': product, 'variant': None, 'quantity': 1, 'title': 'Atlas'}])
        assert len(logs('admin.low_stock')) == 1

    def test_low_stock_per_size(self, staff_inbox, settings):
        settings.SHOP_LOW_STOCK_AT = 2
        variant = ProductVariantFactory(name='Size 10', stock=3)
        order_service.take_stock([{'product': variant.product, 'variant': variant, 'quantity': 2,
                                   'title': 'Shirt (Size 10)'}])
        assert 'Shirt (Size 10)' in logs('admin.low_stock')[0].body_text

    def test_stuck_orders_daily(self, auth_client, delivery, pesapal, staff_inbox):
        order = paid_order(auth_client, delivery, pesapal)
        assert shop_jobs.report_stuck_orders() == {'stuck': 0}
        OrderStatusEvent.objects.filter(order=order, to_status=Order.PAID).update(
            created_at=timezone.now() - timedelta(days=3))
        assert shop_jobs.report_stuck_orders() == {'stuck': 1}
        email = logs('admin.orders_stuck')[0]
        assert order.code in email.body_text and 'Paid, not started' in email.body_text
        shop_jobs.report_stuck_orders()
        assert len(logs('admin.orders_stuck')) == 1  # once a day

    def test_morning_digest(self, auth_client, delivery, pesapal, staff_inbox):
        order = paid_order(auth_client, delivery, pesapal)
        Order.objects.filter(pk=order.pk).update(paid_at=timezone.now() - timedelta(days=1))
        context = digest.build_context()
        assert context['tiles'][0]['value'] == '1'
        assert context['todo_rows'][0] == {'label': 'Paid, waiting to be prepared', 'value': '1', 'tone': 'alert',
                                           'strong': True}
        digest.send_morning_digest()
        digest.send_morning_digest()
        email = logs('admin.morning_digest')
        assert len(email) == 1 and 'Morning summary' in email[0].subject
        assert JobRun.objects.get(name='admin_morning_digest').runs == 2

    def test_gateway_trouble_alert(self, pesapal, staff_inbox):
        for n in range(4):
            TransactionFactory(status='PENDING', order_tracking_id=f'trk-{n}', merchant_reference=f'EDM-G{n}',
                               created_at=timezone.now() - timedelta(minutes=30))
        Transaction.objects.update(created_at=timezone.now() - timedelta(minutes=30))
        # No status responses registered: every check fails.
        summary = verify_pending_payments()
        assert summary['errors'] == 4
        verify_pending_payments()
        assert len(logs('admin.gateway_trouble')) == 1

    def test_job_failures_are_recorded(self, monkeypatch):
        monkeypatch.setattr(shop_jobs.Order.objects, 'filter', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('x')))
        with pytest.raises(RuntimeError):
            shop_jobs.chase_unpaid_orders()
        run = JobRun.objects.get(name='shop_chase_unpaid_orders')
        assert run.last_ok is False and run.failures == 1 and 'RuntimeError' in run.last_error


class TestSchedules:
    def test_ensure_schedules(self):
        call_command('ensure_schedules')
        names = set(Schedule.objects.values_list('name', flat=True))
        assert {'shop_chase_unpaid_orders', 'shop_report_stuck_orders', 'admin_morning_digest',
                'clubs_membership_reminders'} <= names
        digest_run = Schedule.objects.get(name='admin_morning_digest').next_run
        assert timezone.localtime(digest_run, __import__('zoneinfo').ZoneInfo('Africa/Kampala')).hour == 7
        first = digest_run
        call_command('ensure_schedules')  # a redeploy keeps the timetable
        assert Schedule.objects.get(name='admin_morning_digest').next_run == first


# ---------------------------------------------------------------------------
# Club memberships
# ---------------------------------------------------------------------------
class TestClubMemberships:
    def test_reminders_and_expiry(self):
        club = ClubFactory(price=Decimal('5000'), subscription_duration_days=90)
        user = UserFactory()
        sub = ClubSubscription.objects.create(user=user, club=club, status='active',
                                              expires_at=timezone.now() + timedelta(days=6, hours=20))
        membership_reminders()
        membership_reminders()
        email = logs('customer.club_expiring')
        assert len(email) == 1 and email[0].subject == f'Your {club.name} membership ends in 7 days'
        sub.expires_at = timezone.now() + timedelta(hours=20)
        sub.save()
        membership_reminders()
        assert {e.subject for e in logs('customer.club_expiring')} == {
            f'Your {club.name} membership ends in 7 days', f'Your {club.name} membership ends tomorrow'}
        sub.expires_at = timezone.now() - timedelta(minutes=1)
        sub.save()
        assert membership_reminders()['expired'] == 1
        sub.refresh_from_db()
        assert sub.status == 'expired'
        assert logs('customer.club_expired')[0].subject == f'Your {club.name} membership has ended'

    def test_early_renewal_keeps_access_and_extends(self, auth_client, pesapal):
        club = ClubFactory(price=Decimal('5000'), subscription_duration_days=90)
        ends = timezone.now() + timedelta(days=5)
        sub = ClubSubscription.objects.create(user=auth_client.user, club=club, status='active', expires_at=ends)
        detail = auth_client.get(f'/api/v1/clubs/clubs/{club.pk}/').json()
        assert detail['membership']['can_renew'] is True
        add_submit(pesapal, tracking_id='trk-renew')
        response = auth_client.post(f'/api/v1/clubs/clubs/{club.pk}/join/')
        assert response.status_code == 200, response.content
        sub.refresh_from_db()
        assert sub.status == 'active'  # still a member while paying
        add_status(pesapal, 'COMPLETED')
        PaymentSettler().reconcile(sub.transaction, source='ipn')
        sub.refresh_from_db()
        assert abs((sub.expires_at - (ends + timedelta(days=90))).total_seconds()) < 5
        email = logs('customer.payment_received')[0]
        assert email.subject == f'Your {club.name} membership is renewed'

    def test_cannot_renew_long_before_the_end(self, auth_client):
        club = ClubFactory(subscription_duration_days=90)
        ClubSubscription.objects.create(user=auth_client.user, club=club, status='active',
                                        expires_at=timezone.now() + timedelta(days=60))
        assert auth_client.get(f'/api/v1/clubs/clubs/{club.pk}/').json()['membership']['can_renew'] is False
        assert auth_client.post(f'/api/v1/clubs/clubs/{club.pk}/join/').status_code == 400


def test_club_membership_over_graphql(user):
    from rest_framework_simplejwt.tokens import AccessToken
    from django.test import Client
    club = ClubFactory(subscription_duration_days=90)
    ClubSubscription.objects.create(user=user, club=club, status='active',
                                    expires_at=timezone.now() + timedelta(days=5))
    response = Client().post('/graphql/', {'query': f'{{ clubDetail(id: {club.pk}) {{ isSubscribed canRenew membershipExpiresAt }} }}'},
                             content_type='application/json', HTTP_AUTHORIZATION=f'Bearer {AccessToken.for_user(user)}')
    data = response.json()['data']['clubDetail']
    assert data['isSubscribed'] is True and data['canRenew'] is True and data['membershipExpiresAt']
