import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db import transaction as db_transaction
from django.db.models import F
from django.utils import timezone

from core.jobs import tracked

from notifications.service import NotificationService

from .gateways.pesapal import PesaPalError, PesaPalGateway, StatusResult
from .handlers import get_handler
from .models import Transaction, Wallet

logger = logging.getLogger(__name__)


def pending_expiry():
    return timedelta(hours=getattr(settings, 'PAYMENT_PENDING_EXPIRY_HOURS', 24))


# ---------------------------------------------------------------------------
# Starting a payment
# ---------------------------------------------------------------------------
def start_payment(user, amount, description, transaction_type, ref_prefix, link=None, gateway=None):
    """
    Create a PENDING transaction, let the caller link it to its own record,
    then ask PesaPal for a payment page.

    Returns (transaction, SubmitResult or None). None means the gateway could
    not be reached; the transaction stays PENDING and is expired by the sweep.
    """
    with db_transaction.atomic():
        txn = Transaction.objects.create(
            user=user,
            amount=amount,
            description=description,
            merchant_reference=f'{ref_prefix}-{uuid.uuid4().hex[:8].upper()}',
            transaction_type=transaction_type,
            status='PENDING',
        )
        if link:
            link(txn)
    return txn, submit_to_gateway(txn, gateway=gateway)


def pay_with_wallet(user, amount, description, transaction_type, ref_prefix, link=None):
    """
    Pay in full from the user's wallet. The transaction is created COMPLETED and
    the type's handler runs in the same database transaction, so either
    everything happens or nothing does. Raises InsufficientFunds.
    """
    with db_transaction.atomic():
        txn = Transaction.objects.create(
            user=user,
            amount=amount,
            description=description,
            merchant_reference=f'{ref_prefix}-{uuid.uuid4().hex[:8].upper()}',
            transaction_type=transaction_type,
            status='PENDING',
            payment_method='WALLET',
        )
        if link:
            link(txn)
        Wallet.for_user(user).debit(
            amount, 'PURCHASE', reference=txn.merchant_reference, transaction=txn, note=description[:255],
        )
        txn.status = 'COMPLETED'
        txn.settled_at = timezone.now()
        txn.save(update_fields=['status', 'settled_at', 'updated_at'])
        get_handler(transaction_type).on_completed(txn)
        NotificationService.payment_received(txn)
    return txn


def settle_before_retry(txn):
    """
    Before starting a new payment for something that already has an open one,
    ask PesaPal about the open one. Returns True if it turns out to be paid.
    """
    if txn is None or txn.status != 'PENDING' or not txn.order_tracking_id:
        return False
    txn = PaymentSettler().reconcile(txn, source='retry').transaction
    return txn.status == 'COMPLETED'


def submit_to_gateway(txn, gateway=None):
    gateway = gateway or PesaPalGateway()
    try:
        result = gateway.submit_order(txn, settings.PESAPAL_CALLBACK_URL)
    except PesaPalError as exc:
        logger.error('PesaPal submit failed for %s: %s', txn.merchant_reference, exc)
        return None
    txn.order_tracking_id = result.order_tracking_id
    txn.save(update_fields=['order_tracking_id', 'updated_at'])
    return result


# ---------------------------------------------------------------------------
# Settling a payment
# ---------------------------------------------------------------------------
@dataclass
class SettleOutcome:
    transaction: Transaction
    changed: bool = False
    error: str = ''


class PaymentSettler:
    """
    The only place a payment's outcome is applied. The IPN, the return page
    and the sweep all go through reconcile(); the row is locked and the
    handler runs only when the status really changes.
    """

    def __init__(self, gateway=None):
        self.gateway = gateway or PesaPalGateway()

    def reconcile(self, txn, source='manual'):
        if not txn.order_tracking_id:
            if txn.status == 'PENDING' and timezone.now() - txn.created_at > pending_expiry():
                return self.expire(txn, source=source)
            return SettleOutcome(txn, error='no tracking id')

        try:
            result = self.gateway.get_transaction_status(txn.order_tracking_id)
        except PesaPalError as exc:
            logger.warning('Status check failed for %s (%s): %s', txn.merchant_reference, source, exc)
            Transaction.objects.filter(pk=txn.pk).update(last_checked_at=timezone.now())
            return SettleOutcome(txn, error=str(exc))

        return self.apply(txn, result, source=source)

    def apply(self, txn, result: StatusResult, source='manual'):
        with db_transaction.atomic():
            locked = Transaction.objects.select_for_update().get(pk=txn.pk)
            new_status = self._next_status(locked, result.status)
            locked.raw_status = result.raw
            locked.last_checked_at = timezone.now()
            if result.payment_method:
                locked.payment_method = result.payment_method[:50]

            changed = new_status != locked.status
            previous = locked.status
            if changed:
                locked.status = new_status
                if new_status == 'COMPLETED' and not locked.settled_at:
                    locked.settled_at = timezone.now()
            locked.save()

            if changed:
                logger.info('Payment %s: %s -> %s (%s)', locked.merchant_reference, previous, new_status, source)
                self._dispatch(locked, previous, new_status)

        return SettleOutcome(locked, changed=changed)

    def expire(self, txn, source='sweep'):
        with db_transaction.atomic():
            locked = Transaction.objects.select_for_update().get(pk=txn.pk)
            if locked.status != 'PENDING':
                return SettleOutcome(locked)
            locked.status = 'INVALID'
            locked.last_checked_at = timezone.now()
            locked.save(update_fields=['status', 'last_checked_at', 'updated_at'])
            logger.info('Payment %s expired unpaid (%s)', locked.merchant_reference, source)
            get_handler(locked.transaction_type).on_expired(locked)
        return SettleOutcome(locked, changed=True)

    @staticmethod
    def _next_status(txn, reported):
        current = txn.status
        if reported == current:
            return current
        if current == 'REVERSED':
            return current
        if current == 'COMPLETED':
            # A completed payment can only be reversed afterwards.
            return 'REVERSED' if reported == 'REVERSED' else current
        if reported == 'COMPLETED':
            return 'COMPLETED'
        if reported == 'INVALID':
            # PesaPal reports INVALID while the customer has not paid yet.
            if current == 'PENDING' and timezone.now() - txn.created_at > pending_expiry():
                return 'INVALID'
            return current
        if reported == 'REVERSED':
            # Reversal of a payment that never completed means it failed.
            return 'FAILED' if current == 'PENDING' else current
        return reported  # FAILED

    @staticmethod
    def _dispatch(txn, previous, new_status):
        handler = get_handler(txn.transaction_type)
        if new_status == 'COMPLETED':
            handler.on_completed(txn)
            if txn.transaction_type != 'TOPUP' and not has_linked_objects(txn):
                logger.error('Payment %s completed but nothing is linked to it; needs manual follow-up',
                             txn.merchant_reference)
            NotificationService.payment_received(txn)
        elif new_status == 'REVERSED':
            handler.on_reversed(txn)
        elif new_status == 'FAILED':
            handler.on_failed(txn)
            NotificationService.payment_failed(txn)
        elif new_status == 'INVALID':
            handler.on_expired(txn)


def has_linked_objects(txn):
    return any(
        getattr(txn, rel).exists()
        for rel in ('orders', 'shop_orders', 'material_orders', 'coaching_sessions', 'club_subscriptions')
    )


# ---------------------------------------------------------------------------
# Sweep
# ---------------------------------------------------------------------------
@tracked('payments_verify_pending')
def verify_pending_payments(min_age_minutes=5, limit=200):
    """Re-check payments still PENDING, to catch missed or late IPNs."""
    cutoff = timezone.now() - timedelta(minutes=min_age_minutes)
    pending = (
        Transaction.objects.filter(status='PENDING', created_at__lte=cutoff)
        .order_by(F('last_checked_at').asc(nulls_first=True), 'created_at')[:limit]
    )
    settler = PaymentSettler()
    summary = {'checked': 0, 'changed': 0, 'errors': 0}
    last_error = ''
    for txn in pending:
        outcome = settler.reconcile(txn, source='sweep')
        summary['checked'] += 1
        summary['changed'] += int(outcome.changed)
        if outcome.error and outcome.error != 'no tracking id':
            summary['errors'] += 1
            last_error = outcome.error
    if summary['checked']:
        logger.info('Pending payments sweep: %s', summary)
    if summary['errors'] >= 3 and summary['errors'] * 2 >= summary['checked']:
        report_gateway_trouble(summary['errors'], summary['checked'], last_error)
    return summary


def report_gateway_trouble(errors, checked, last_error):
    from django.urls import reverse

    from notifications.format import admin_url
    from notifications.mailer import Mailer
    Mailer.send_admin(
        'admin.gateway_trouble',
        {'errors': errors,
         'errors_text': f'{errors} of {checked} payment checks failed.',
         'sample_rows': [{'label': 'Error', 'value': last_error[:300]}],
         'admin_button': {'text': 'Open pending payments',
                          'url': admin_url('admin:payments_transaction_changelist') + '?status__exact=PENDING'}},
        title='PesaPal is not responding',
        body=f'{errors} of {checked} payment checks failed. Last error: {last_error[:200]}',
        link=reverse('admin:payments_transaction_changelist') + '?status__exact=PENDING',
        # At most one alert every two hours while the problem lasts.
        dedupe_key='gateway_trouble', dedupe_hours=2,
    )
