from datetime import timedelta
from decimal import Decimal
from io import StringIO

import pytest
from django.core import mail
from django.core.mail.backends.base import BaseEmailBackend
from django.core.management import call_command
from django.db import transaction
from django.utils import timezone

from eduquest.models import MaterialOrder
from notifications.events import MAIL_EVENTS
from notifications.mailer import Mailer, prune_logs, retry_failed
from notifications.models import AdminNotification, EmailLog
from notifications.sample_data import sample_context
from payments.models import Wallet
from payments.services import PaymentSettler
from tests.factories import (
    CoachingSessionFactory, MaterialOrderFactory, TransactionFactory, UserFactory,
)
from tests.pesapal_mock import add_status

pytestmark = pytest.mark.django_db


class BrokenBackend(BaseEmailBackend):
    def send_messages(self, messages):
        raise ConnectionRefusedError('SMTP server unreachable')


def sent_to(address, event_key=None):
    logs = EmailLog.objects.filter(to=address, status='sent')
    return logs.filter(event_key=event_key) if event_key else logs


@pytest.fixture
def commit(django_capture_on_commit_callbacks):
    """Run on_commit callbacks (the real delivery path) at the end of the block."""
    return lambda: django_capture_on_commit_callbacks(execute=True)


@pytest.fixture(autouse=True)
def _staff(settings):
    settings.NOTIFY_EMAILS = ['ops@example.com']


# ---------------------------------------------------------------------------
# Mailer guarantees
# ---------------------------------------------------------------------------
class TestMailer:
    def test_sends_html_and_text_after_commit(self, user, commit):
        with commit():
            log = Mailer.send('quest.order_approved', user.email, sample_context('quest.order_approved'), user=user)
            assert len(mail.outbox) == 0  # nothing leaves before the transaction commits
        log.refresh_from_db()
        assert log.status == 'sent' and log.sent_at and log.attempts == 1
        message = mail.outbox[0]
        assert message.to == [user.email]
        assert message.subject == 'Your EduQuest order EQ-2026-0042 is approved'
        assert message.alternatives[0][1] == 'text/html'
        assert '<' not in message.body and 'Kampala Parents School' in message.body

    def test_rolled_back_transaction_sends_nothing(self, user, commit):
        with commit():
            try:
                with transaction.atomic():
                    Mailer.send('quest.order_approved', user.email, sample_context('quest.order_approved'))
                    raise RuntimeError('checkout failed')
            except RuntimeError:
                pass
        assert mail.outbox == []
        assert not EmailLog.objects.exists()

    def test_duplicate_is_skipped(self, user, commit):
        with commit():
            Mailer.send('quest.order_approved', user.email, sample_context('quest.order_approved'), dedupe_key='k1')
            second = Mailer.send('quest.order_approved', user.email, sample_context('quest.order_approved'),
                                 dedupe_key='k1')
        assert second.status == 'skipped' and second.reason == 'duplicate'
        assert len(mail.outbox) == 1

    def test_dedupe_window_expires(self, user, commit):
        with commit():
            first = Mailer.send('quest.order_approved', user.email, sample_context('quest.order_approved'),
                                dedupe_key='k2', dedupe_hours=1)
        EmailLog.objects.filter(pk=first.pk).update(created_at=timezone.now() - timedelta(hours=2))
        with commit():
            Mailer.send('quest.order_approved', user.email, sample_context('quest.order_approved'),
                        dedupe_key='k2', dedupe_hours=1)
        assert len(mail.outbox) == 2

    def test_suppressed_address_is_skipped(self, user, commit):
        user.profile.email_suppressed_at = timezone.now()
        user.profile.save()
        with commit():
            log = Mailer.send('quest.order_approved', user.email, sample_context('quest.order_approved'), user=user)
        assert log.status == 'skipped' and log.reason == 'address suppressed'
        assert mail.outbox == []

    def test_disabled_event_is_skipped(self, user, settings, commit):
        settings.MAIL_DISABLED_EVENTS = ['quest.order_approved']
        with commit():
            log = Mailer.send('quest.order_approved', user.email, sample_context('quest.order_approved'))
        assert log.status == 'skipped' and log.reason == 'event disabled'

    def test_missing_address_is_skipped(self, commit):
        with commit():
            log = Mailer.send('quest.order_approved', '', sample_context('quest.order_approved'))
        assert log.status == 'skipped' and log.reason == 'no recipient address'

    def test_unknown_event_never_raises(self):
        log = Mailer.send('nope.event', 'a@example.com', {})
        assert log.status == 'failed' and 'queue error' in log.reason

    def test_smtp_failure_is_logged_then_retried(self, user, settings, commit):
        settings.EMAIL_BACKEND = 'tests.test_notifications.BrokenBackend'
        with commit():
            log = Mailer.send('quest.order_approved', user.email, sample_context('quest.order_approved'))
        log.refresh_from_db()
        assert log.status == 'failed' and 'unreachable' in log.reason and log.attempts == 1

        settings.EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'
        EmailLog.objects.filter(pk=log.pk).update(updated_at=timezone.now() - timedelta(minutes=15))
        assert retry_failed() == {'retried': 1, 'sent': 1}
        log.refresh_from_db()
        assert log.status == 'sent' and log.attempts == 2

    def test_retry_gives_up_after_max_attempts(self, settings):
        EmailLog.objects.create(event_key='quest.order_approved', audience='user', to='x@example.com',
                                status='failed', attempts=settings.MAIL_MAX_ATTEMPTS)
        EmailLog.objects.update(updated_at=timezone.now() - timedelta(hours=1))
        assert retry_failed()['retried'] == 0

    def test_prune_old_logs(self):
        old = EmailLog.objects.create(event_key='x', audience='user', to='x@example.com', status='sent')
        EmailLog.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=400))
        EmailLog.objects.create(event_key='x', audience='user', to='y@example.com', status='sent')
        assert prune_logs() == 1
        assert EmailLog.objects.count() == 1

    def test_admin_alert_goes_to_staff_and_bell(self, commit):
        with commit():
            Mailer.send_admin('admin.quest_order_received', sample_context('admin.quest_order_received'),
                              title='New request', link='/admin/')
        assert AdminNotification.objects.get().title == 'New request'
        assert mail.outbox[0].to == ['ops@example.com']

    def test_admin_falls_back_to_superusers(self, settings, commit):
        settings.NOTIFY_EMAILS = []
        UserFactory(username='boss', is_superuser=True, is_staff=True)
        with commit():
            Mailer.send_admin('admin.quest_order_received', sample_context('admin.quest_order_received'), title='t')
        assert mail.outbox[0].to == ['boss@example.com']


# ---------------------------------------------------------------------------
# Payment emails
# ---------------------------------------------------------------------------
class TestPaymentEmails:
    def test_completed_payment_sends_one_receipt_and_one_admin_alert(self, api_client, pesapal, commit):
        txn = TransactionFactory(transaction_type='TOPUP', amount=Decimal('20000'))
        for _ in range(3):
            add_status(pesapal, 'COMPLETED')
            with commit():
                api_client.get('/api/v1/ipn/handler/', {'OrderTrackingId': txn.order_tracking_id,
                                                        'OrderMerchantReference': txn.merchant_reference})
        customer = [m for m in mail.outbox if m.to == [txn.user.email]]
        staff = [m for m in mail.outbox if m.to == ['ops@example.com']]
        assert len(customer) == 1 and len(staff) == 1
        assert customer[0].subject == 'UGX 20,000 added to your EduMerc wallet'
        filename, content, mimetype = customer[0].attachments[0]
        assert mimetype == 'application/pdf' and content.startswith(b'%PDF')
        assert filename == f'EduMerc-receipt-{txn.merchant_reference}.pdf'
        assert 'UGX 20,000' in customer[0].body
        assert AdminNotification.objects.filter(kind='admin.payment_received').count() == 1

    def test_failed_payment_email(self, pesapal, commit):
        txn = TransactionFactory(transaction_type='TOPUP')
        add_status(pesapal, 'FAILED')
        with commit():
            PaymentSettler().reconcile(txn)
        assert sent_to(txn.user.email, 'customer.payment_failed').count() == 1
        assert not sent_to(txn.user.email, 'customer.payment_received').exists()

    def test_pending_invalid_sends_nothing(self, pesapal, commit):
        txn = TransactionFactory()
        add_status(pesapal, 'INVALID')
        with commit():
            PaymentSettler().reconcile(txn)
        assert mail.outbox == []

    def test_wallet_payment_sends_receipt(self, auth_client, commit):
        Wallet.for_user(auth_client.user).credit(Decimal('200000'), 'TOPUP')
        with commit():
            m_order = MaterialOrderFactory(user=auth_client.user)
        mail.outbox.clear()
        with commit():
            auth_client.post(f'/api/v1/quest/orders/{m_order.id}/pay-with-wallet/')
        customer = sent_to(auth_client.user.email, 'customer.payment_received').get()
        assert customer.subject.endswith('is paid') and customer.subject.startswith('EduQuest order')
        # The quest "PAID" status change itself sends no second email.
        assert EmailLog.objects.filter(to=auth_client.user.email, status='sent').count() == 2  # received + paid


# ---------------------------------------------------------------------------
# EduCoach and EduQuest status emails: only on real changes
# ---------------------------------------------------------------------------
class TestCoachEmails:
    def test_booking_lifecycle(self, pesapal, commit):
        with commit():
            session = CoachingSessionFactory(status='pending')
        coach_email, student_email = session.coach.user.email, session.student.email
        assert sent_to(coach_email, 'coach.booking_requested').count() == 1

        with commit():
            session.note = 'edited'
            session.save()  # no status change
        assert EmailLog.objects.filter(to=student_email).count() == 0

        with commit():
            session.status = 'confirmed'
            session.save()
            session.save()  # saving again does not resend
        assert sent_to(student_email, 'coach.booking_confirmed').count() == 1

        txn = TransactionFactory(user=session.student, transaction_type='COACH')
        session.transaction = txn
        session.save()
        add_status(pesapal, 'COMPLETED')
        with commit():
            PaymentSettler().reconcile(txn)
        assert sent_to(coach_email, 'coach.session_paid').count() == 1
        assert sent_to(student_email, 'customer.payment_received').count() == 1

    def test_cancelled(self, commit):
        session = CoachingSessionFactory(status='confirmed')
        with commit():
            session.status = 'cancelled'
            session.save()
        log = sent_to(session.student.email, 'coach.booking_cancelled').get()
        assert 'Find a coach' in log.body_html


class TestQuestEmails:
    def test_new_request_tells_customer_and_staff(self, commit):
        with commit():
            m_order = MaterialOrderFactory(status='PENDING')
        assert sent_to(m_order.user.email, 'quest.order_received').count() == 1
        assert sent_to('ops@example.com', 'admin.quest_order_received').count() == 1
        assert AdminNotification.objects.filter(kind='admin.quest_order_received').exists()

    def test_uses_order_contact_email(self, commit):
        with commit():
            m_order = MaterialOrderFactory(status='PENDING', email='bursar@school.ug')
        assert sent_to('bursar@school.ug', 'quest.order_received').exists()

    def test_approval_sent_once(self, commit):
        m_order = MaterialOrderFactory(status='PENDING')
        with commit():
            m_order.status = 'APPROVED'
            m_order.save()
            m_order.save()
        assert sent_to(m_order.user.email, 'quest.order_approved').count() == 1

    def test_declined_and_completed(self, commit):
        declined = MaterialOrderFactory(status='PENDING')
        done = MaterialOrderFactory(status='PAID')
        with commit():
            declined.status = 'DECLINED'
            declined.save()
            done.status = 'COMPLETED'
            done.save()
        assert sent_to(declined.user.email, 'quest.order_declined').exists()
        assert sent_to(done.user.email, 'quest.order_completed').exists()


# ---------------------------------------------------------------------------
# Receipt, templates, test command
# ---------------------------------------------------------------------------
class TestReceipt:
    def test_download(self, auth_client):
        txn = TransactionFactory(user=auth_client.user, status='COMPLETED', settled_at=timezone.now())
        response = auth_client.get('/api/v1/payments/receipt/', {'merchant_reference': txn.merchant_reference})
        assert response.status_code == 200
        assert response['Content-Type'] == 'application/pdf'
        assert response.content.startswith(b'%PDF')

    def test_download_by_transaction_id(self, auth_client):
        txn = TransactionFactory(user=auth_client.user, status='COMPLETED', settled_at=timezone.now())
        response = auth_client.get('/api/v1/payments/receipt/', {'transaction': str(txn.pk)})
        assert response.status_code == 200 and response.content.startswith(b'%PDF')
        assert auth_client.get('/api/v1/payments/receipt/', {'transaction': 'not-a-uuid'}).status_code == 404

    def test_only_completed(self, auth_client):
        txn = TransactionFactory(user=auth_client.user)
        response = auth_client.get('/api/v1/payments/receipt/', {'merchant_reference': txn.merchant_reference})
        assert response.status_code == 400

    def test_only_own(self, auth_client):
        txn = TransactionFactory(status='COMPLETED')
        response = auth_client.get('/api/v1/payments/receipt/', {'merchant_reference': txn.merchant_reference})
        assert response.status_code == 404


@pytest.mark.parametrize('event_key', list(MAIL_EVENTS))
def test_every_template_renders_cleanly(event_key, commit):
    with commit():
        log = Mailer.send(event_key, 'qa@example.com', sample_context(event_key))
    log.refresh_from_db()
    assert log.status == 'sent', log.reason
    assert '{{' not in log.body_html and '{%' not in log.body_html
    assert log.subject and '{{' not in log.subject
    assert len(log.body_html.encode()) < 100_000  # Gmail clips larger messages


def test_send_test_mail_command(commit):
    out = StringIO()
    with commit():
        call_command('send_test_mail', 'all', 'qa@example.com', stdout=out)
    assert out.getvalue().count(' queued') + out.getvalue().count(' sent') == len(MAIL_EVENTS)
    assert len(mail.outbox) == len(MAIL_EVENTS)
