"""
What each kind of payment does once its outcome is known.

Every handler gets the locked Transaction inside the settlement's database
transaction and is only called when the payment status actually changes, so
each method runs once per outcome.
"""
import logging
from datetime import timedelta

from django.utils import timezone

logger = logging.getLogger(__name__)


class PaymentHandler:
    def on_completed(self, txn):
        pass

    def on_failed(self, txn):
        """Payment attempt failed; the customer may try again."""

    def on_expired(self, txn):
        """Payment was never completed and the attempt is abandoned."""
        self.on_failed(txn)

    def on_reversed(self, txn):
        pass


def shop_orders(txn):
    return list(txn.shop_orders.all()) or list(txn.orders.all())


class ShopHandler(PaymentHandler):
    def on_completed(self, txn):
        from edushop import orders
        for order in shop_orders(txn):
            orders.payment_completed(order, txn)

    def on_failed(self, txn):
        from edushop import orders
        for order in shop_orders(txn):
            orders.payment_failed(order, txn)

    def on_expired(self, txn):
        from edushop import orders
        for order in shop_orders(txn):
            orders.payment_abandoned(order, txn)

    def on_reversed(self, txn):
        from edushop import orders
        for order in shop_orders(txn):
            orders.payment_reversed(order, txn)


class QuestHandler(PaymentHandler):
    def on_completed(self, txn):
        for m_order in txn.material_orders.exclude(status__in=['PAID', 'COMPLETED']):
            m_order.status = 'PAID'
            m_order.save()

    def on_reversed(self, txn):
        for m_order in txn.material_orders.exclude(status='CANCELLED'):
            m_order.status = 'CANCELLED'
            m_order.save()


class CoachHandler(PaymentHandler):
    def on_completed(self, txn):
        for session in txn.coaching_sessions.exclude(payment_status='paid'):
            session.payment_status = 'paid'
            session.save()

    def on_reversed(self, txn):
        for session in txn.coaching_sessions.exclude(payment_status='cancelled'):
            session.payment_status = 'cancelled'
            session.save()


class ClubHandler(PaymentHandler):
    def on_completed(self, txn):
        now = timezone.now()
        for sub in txn.club_subscriptions.select_related('club'):
            days = sub.club.subscription_duration_days
            if days > 0:
                start = sub.expires_at if (sub.status == 'active' and sub.expires_at and sub.expires_at > now) else now
                sub.expires_at = start + timedelta(days=days)
            else:
                sub.expires_at = None
            sub.status = 'active'
            sub.save(update_fields=['status', 'expires_at', 'updated_at'])

    def on_expired(self, txn):
        txn.club_subscriptions.filter(status='pending').update(status='cancelled', updated_at=timezone.now())

    def on_reversed(self, txn):
        txn.club_subscriptions.exclude(status='cancelled').update(status='cancelled', updated_at=timezone.now())


class TopupHandler(PaymentHandler):
    def on_completed(self, txn):
        from .models import Wallet, WalletEntry

        if WalletEntry.objects.filter(transaction=txn, kind='TOPUP').exists():
            return
        Wallet.for_user(txn.user).credit(
            txn.amount, 'TOPUP', reference=txn.merchant_reference, transaction=txn,
            note='Wallet top-up',
        )

    def on_reversed(self, txn):
        from .models import Wallet, WalletEntry

        credited = WalletEntry.objects.filter(transaction=txn, kind='TOPUP').exists()
        reversed_already = WalletEntry.objects.filter(transaction=txn, kind='REVERSAL').exists()
        if credited and not reversed_already:
            Wallet.for_user(txn.user).debit(
                txn.amount, 'REVERSAL', reference=txn.merchant_reference, transaction=txn,
                note='Top-up reversed by the payment provider', allow_negative=True,
            )


class LinkedObjectsHandler(PaymentHandler):
    """
    For untyped payments: applies every handler whose objects are linked to the
    transaction. Covers transactions created before payments carried a type.
    """
    handlers = (ShopHandler(), QuestHandler(), CoachHandler(), ClubHandler())

    def _each(self, method, txn):
        for handler in self.handlers:
            getattr(handler, method)(txn)

    def on_completed(self, txn):
        self._each('on_completed', txn)

    def on_failed(self, txn):
        self._each('on_failed', txn)

    def on_expired(self, txn):
        self._each('on_expired', txn)

    def on_reversed(self, txn):
        self._each('on_reversed', txn)


HANDLERS = {
    'SHOP': ShopHandler(),
    'QUEST': QuestHandler(),
    'COACH': CoachHandler(),
    'CLUB': ClubHandler(),
    'TOPUP': TopupHandler(),
    'ORDER': LinkedObjectsHandler(),
}


def get_handler(transaction_type):
    return HANDLERS.get(transaction_type, HANDLERS['ORDER'])
