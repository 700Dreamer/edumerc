"""
Everything that changes an order after it is placed: status changes (with the
timeline), reserving and releasing stock, the wallet part of a payment, and
what happens when a payment completes, fails or never arrives.
"""
import logging
from collections import defaultdict
from decimal import Decimal

from django.conf import settings
from django.db import transaction as db_transaction
from django.urls import reverse
from django.utils import timezone

from core.jobs import tracked

from notifications.models import AdminNotification
from payments.models import InsufficientFunds, Wallet

from .models import Order, OrderStatusEvent, Product, ProductVariant

logger = logging.getLogger(__name__)

O = Order
ALLOWED = {
    O.PENDING_PAYMENT: {O.PAID, O.CANCELLED},
    O.PAID: {O.PROCESSING, O.READY_FOR_PICKUP, O.OUT_FOR_DELIVERY, O.DELIVERED, O.COMPLETED, O.REFUNDED},
    O.PROCESSING: {O.READY_FOR_PICKUP, O.OUT_FOR_DELIVERY, O.DELIVERED, O.REFUNDED},
    O.READY_FOR_PICKUP: {O.DELIVERED, O.REFUNDED},
    # A failed delivery attempt goes back to being prepared.
    O.OUT_FOR_DELIVERY: {O.DELIVERED, O.PROCESSING, O.REFUNDED},
    O.DELIVERED: {O.COMPLETED, O.REFUNDED},
    # Only a payment that arrives after the order was closed reopens it.
    O.CANCELLED: {O.PAID},
    # Reached only through a completed refund of every item.
    O.COMPLETED: {O.REFUNDED},
    O.REFUNDED: set(),
}

TIMESTAMPS = {
    O.PAID: 'paid_at',
    O.DELIVERED: 'delivered_at',
    O.COMPLETED: 'completed_at',
    O.CANCELLED: 'cancelled_at',
}


class OrderError(Exception):
    def __init__(self, message, code='invalid', status=400, **extra):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.extra = extra

    def as_response_data(self):
        return {'error': self.message, 'code': self.code, **self.extra}


class StockShortage(OrderError):
    pass


def notify_staff(kind, title, body='', order=None):
    link = reverse('admin:edushop_order_change', args=[order.pk]) if order else ''
    try:
        AdminNotification.objects.create(kind=kind, title=title[:255], body=body, link=link)
    except Exception:  # never let a bell entry break an order change
        logger.exception('Could not create admin notification %s', kind)


# ---------------------------------------------------------------------------
# Status changes
# ---------------------------------------------------------------------------
def can_transition(order, to_status):
    return to_status in ALLOWED.get(order.status, set())


def transition(order, to_status, *, actor=None, actor_type='system', note='', notify=True):
    """Move the order to a new status, record it on the timeline and tell the customer."""
    if not can_transition(order, to_status):
        raise OrderError(f'An order that is "{order.get_status_display()}" cannot become '
                         f'"{dict(Order.STATUS_CHOICES).get(to_status, to_status)}".', code='invalid_transition')
    previous = order.status
    order.status = to_status
    fields = ['status', 'updated_at']
    stamp = TIMESTAMPS.get(to_status)
    if stamp and not getattr(order, stamp):
        setattr(order, stamp, timezone.now())
        fields.append(stamp)
    order.save(update_fields=fields)
    event = record(order, previous, to_status, actor=actor, actor_type=actor_type, note=note)
    if notify:
        from notifications.shop import order_status_changed
        order_status_changed(order, previous, to_status, actor_type=actor_type, note=note)
    return event


def record(order, from_status, to_status, *, actor=None, actor_type='system', note=''):
    return OrderStatusEvent.objects.create(
        order=order, from_status=from_status, to_status=to_status, actor_type=actor_type,
        actor=actor if getattr(actor, 'pk', None) else None, note=note[:255],
    )


def note(order, text, *, actor=None, actor_type='system'):
    """A timeline entry that doesn't change the status (e.g. a failed payment attempt)."""
    return record(order, order.status, order.status, actor=actor, actor_type=actor_type, note=text)


# ---------------------------------------------------------------------------
# Stock
# ---------------------------------------------------------------------------
def _lock_stock_rows(lines):
    """Lock the product and size rows involved, in a fixed order to avoid deadlocks."""
    product_ids = sorted({line['product'].pk for line in lines})
    variant_ids = sorted({line['variant'].pk for line in lines if line['variant'] is not None})
    products = {p.pk: p for p in Product.objects.select_for_update().filter(pk__in=product_ids).order_by('pk')}
    variants = {v.pk: v for v in ProductVariant.objects.select_for_update().filter(pk__in=variant_ids).order_by('pk')}
    return products, variants


def take_stock(lines, strict=True):
    """
    Decrement stock for [{'product', 'variant', 'quantity', 'title'}].
    strict: refuse the whole lot if anything is short. Otherwise take what is
    there and return the shortages.
    """
    products, variants = _lock_stock_rows(lines)
    shortages = []
    for line in lines:
        product = products[line['product'].pk]
        if not product.track_stock:
            continue
        holder = variants[line['variant'].pk] if line['variant'] is not None else product
        if holder.stock < line['quantity']:
            shortages.append({'title': line['title'], 'wanted': line['quantity'], 'available': holder.stock})
    if shortages and strict:
        first = shortages[0]
        raise StockShortage(
            f'Only {first["available"]} of "{first["title"]}" left in stock. Please update your cart.',
            code='insufficient_stock', shortages=shortages,
        )
    low_at = settings.SHOP_LOW_STOCK_AT
    running_low = []
    for line in lines:
        product = products[line['product'].pk]
        if not product.track_stock:
            continue
        holder = variants[line['variant'].pk] if line['variant'] is not None else product
        before = holder.stock
        holder.stock = max(holder.stock - line['quantity'], 0)
        holder.save(update_fields=['stock'])
        if before > low_at >= holder.stock:
            running_low.append({'title': line['title'], 'left': holder.stock,
                                'key': f'{product.pk}:{line["variant"].pk if line["variant"] is not None else 0}'})
    if running_low:
        from notifications.shop import low_stock_for_staff
        low_stock_for_staff(running_low)
    return shortages


def order_lines(order):
    return [{'product': item.product, 'variant': item.variant, 'quantity': item.quantity, 'title': item.display_title}
            for item in order.items.select_related('product', 'variant')]


def release_stock(order):
    if not order.stock_held:
        return
    lines = order_lines(order)
    products, variants = _lock_stock_rows(lines)
    for line in lines:
        product = products[line['product'].pk]
        if not product.track_stock:
            continue
        holder = variants[line['variant'].pk] if line['variant'] is not None else product
        holder.stock += line['quantity']
        holder.save(update_fields=['stock'])
    order.stock_held = False
    order.save(update_fields=['stock_held', 'updated_at'])


def held_quantities(user, exclude_order=None):
    """Units the user's own unpaid orders are holding, by (product id, size id)."""
    held = defaultdict(int)
    orders = Order.objects.filter(user=user, status=Order.PENDING_PAYMENT, stock_held=True)
    if exclude_order is not None:
        orders = orders.exclude(pk=exclude_order.pk)
    for order in orders.prefetch_related('items'):
        for item in order.items.all():
            held[(item.product_id, item.variant_id)] += item.quantity
    return held


# ---------------------------------------------------------------------------
# Wallet part
# ---------------------------------------------------------------------------
def take_from_wallet(order, amount):
    """Move part of the order's price from the wallet (held until the order is paid or cancelled)."""
    amount = Decimal(amount)
    if amount <= 0:
        return Decimal('0')
    Wallet.for_user(order.user).debit(amount, 'PURCHASE', reference=order.code,
                                      note=f'Towards order {order.code}')
    order.wallet_applied += amount
    order.save(update_fields=['wallet_applied', 'updated_at'])
    return amount


def return_wallet_part(order, reason):
    """Give the wallet part back; returns the amount returned."""
    amount = order.wallet_applied
    if amount <= 0:
        return Decimal('0')
    Wallet.for_user(order.user).credit(amount, 'REFUND', reference=order.code, note=f'Returned: {reason}'[:255])
    order.wallet_applied = Decimal('0')
    order.save(update_fields=['wallet_applied', 'updated_at'])
    return amount


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------
def cancel_unpaid(order, *, reason, actor=None, actor_type='system', notify=True):
    """Close an unpaid order: release its stock and give back the wallet part."""
    with db_transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        if order.status != Order.PENDING_PAYMENT:
            raise OrderError('Only unpaid orders can be cancelled here.', code='not_cancellable')
        release_stock(order)
        # Kept on the instance for the cancellation email.
        order.wallet_returned = return_wallet_part(order, f'order {order.code} cancelled')
        order.cancel_reason = reason[:255]
        order.save(update_fields=['cancel_reason', 'updated_at'])
        transition(order, Order.CANCELLED, actor=actor, actor_type=actor_type, note=reason, notify=notify)
    return order


def payment_completed(order, txn):
    """The order's payment went through (called once, inside the settlement)."""
    from .cart import remove_ordered

    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.is_paid:
        if order.transaction_id != txn.pk:
            # Two attempts both went through: the customer paid twice.
            order.needs_attention = True
            order.staff_note = (order.staff_note + '\n' if order.staff_note else '') + \
                f'Paid twice: {txn.merchant_reference} also completed. Refund one payment.'
            order.save(update_fields=['needs_attention', 'staff_note', 'updated_at'])
            note(order, f'A second payment ({txn.merchant_reference}) also went through; it will be refunded.')
            notify_staff('shop.order_paid_twice', f'Order {order.code} was paid twice',
                         f'{txn.merchant_reference} completed after the order was already paid.', order)
        return order
    method = 'wallet' if txn.payment_method == 'WALLET' else (txn.payment_method or 'PesaPal')
    paid_note = f'Paid {txn.currency} {txn.amount:,.0f} by {method} ({txn.merchant_reference}).'

    if order.status == Order.CANCELLED:
        _reopen_after_late_payment(order, txn)
        paid_note += ' The payment arrived after the order had been closed.'

    order.transaction = txn
    order.save(update_fields=['transaction', 'updated_at'])
    transition(order, Order.PAID, note=paid_note)
    remove_ordered(order.user, order.items.all())
    if order.coupon_code:
        # The code has done its job; don't carry it into the next order.
        from .models import Cart
        Cart.objects.filter(user=order.user, coupon_code=order.coupon_code).update(coupon_code='')

    from .library import grant_for_order
    grant_for_order(order)
    order.items.filter(kind=Product.KIND_DIGITAL).update(fulfilment_status='FULFILLED')
    if order.items.exists() and not order.items.exclude(kind=Product.KIND_DIGITAL).exists():
        transition(order, Order.COMPLETED, note='Downloads only: nothing to deliver.')
    return order


def _reopen_after_late_payment(order, txn):
    problems = []
    shortages = take_stock(order_lines(order), strict=False)
    order.stock_held = True
    if shortages:
        problems.append('not enough stock for ' + ', '.join(f'{s["title"]} ({s["available"]} of {s["wanted"]})'
                                                             for s in shortages))
    cancelled_wallet_part = order.total_price - txn.amount
    if cancelled_wallet_part > 0:
        try:
            take_from_wallet(order, cancelled_wallet_part)
        except InsufficientFunds:
            problems.append(f'the wallet part ({cancelled_wallet_part:,.0f}) could not be taken again')
    order.cancel_reason = ''
    order.cancelled_at = None
    if problems:
        order.needs_attention = True
        order.staff_note = (order.staff_note + '\n' if order.staff_note else '') + \
            'Paid after it was closed: ' + '; '.join(problems) + '.'
        notify_staff('shop.order_attention', f'Order {order.code} needs attention',
                     f'Paid after it was closed: {"; ".join(problems)}.', order)
    order.save()


def payment_failed(order, txn):
    if order.status == Order.PENDING_PAYMENT:
        note(order, f'Payment attempt {txn.merchant_reference} did not go through.')


def payment_abandoned(order, txn):
    """The payment attempt was closed unpaid; close the order unless a newer attempt is running."""
    if order.status != Order.PENDING_PAYMENT:
        return
    if order.transaction_id and order.transaction_id != txn.pk:
        return
    cancel_unpaid(order, reason='Payment was not completed in time.')


def payment_reversed(order, txn):
    order.needs_attention = True
    order.staff_note = (order.staff_note + '\n' if order.staff_note else '') + \
        f'Payment {txn.merchant_reference} was reversed by the payment provider.'
    order.save(update_fields=['needs_attention', 'staff_note', 'updated_at'])
    note(order, f'Payment {txn.merchant_reference} was reversed by the payment provider.')
    from .library import revoke_for_order
    revoke_for_order(order, f'Payment {txn.merchant_reference} was reversed.')
    notify_staff('shop.payment_reversed', f'Payment for order {order.code} was reversed',
                 'Check with the customer before delivering.', order)


@tracked('shop_expire_unpaid_orders')
def expire_unpaid_orders(limit=200):
    """Scheduled: close unpaid orders whose hold has run out, after one last check with PesaPal."""
    from payments.services import settle_before_retry

    due = Order.objects.filter(status=Order.PENDING_PAYMENT, hold_expires_at__lte=timezone.now()) \
        .select_related('transaction').order_by('hold_expires_at')[:limit]
    summary = {'checked': 0, 'paid': 0, 'cancelled': 0}
    for order in due:
        summary['checked'] += 1
        if settle_before_retry(order.transaction):
            summary['paid'] += 1
            continue
        order.refresh_from_db()
        if order.status == Order.PENDING_PAYMENT:
            cancel_unpaid(order, reason='Not paid in time; the items were released.')
            summary['cancelled'] += 1
    if summary['checked']:
        logger.info('Unpaid orders sweep: %s', summary)
    return summary
