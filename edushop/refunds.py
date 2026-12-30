"""
Refunds: a customer asks, staff decide, money goes back.

Refunds go to the customer's EduMerc wallet by default and complete at once.
Staff may instead pay by mobile money, bank or cash; those wait as "approved"
until staff record the payout reference.
"""
from datetime import timedelta
from decimal import Decimal

from django.db import transaction as db_transaction
from django.utils import timezone

from payments.models import Wallet

from . import orders as order_service
from .models import LibraryItem, Order, OrderItem, Product, ProductVariant, Refund, RefundItem, ShopSettings

OrderError = order_service.OrderError

# Statuses from which an order can be refunded.
REFUNDABLE_STATES = (Order.PAID, Order.PROCESSING, Order.READY_FOR_PICKUP, Order.OUT_FOR_DELIVERY, Order.DELIVERED,
                     Order.COMPLETED)
NOT_YET_DELIVERED = (Order.PAID, Order.PROCESSING, Order.READY_FOR_PICKUP)


# ---------------------------------------------------------------------------
# What can be refunded
# ---------------------------------------------------------------------------
def open_refund(order):
    return order.refunds.filter(status__in=Refund.OPEN_STATES).first()


def remaining_quantities(order, exclude=None):
    """Units of each order line not yet refunded and not part of a refund in progress."""
    remaining = {item.pk: item.quantity - item.refunded_quantity for item in order.items.all()}
    pending = RefundItem.objects.filter(refund__order=order, refund__status__in=Refund.OPEN_STATES)
    if exclude is not None:
        pending = pending.exclude(refund=exclude)
    for line in pending:
        remaining[line.order_item_id] = remaining.get(line.order_item_id, 0) - line.quantity
    return {pk: max(qty, 0) for pk, qty in remaining.items()}


def downloaded_product_ids(order):
    return set(LibraryItem.objects.filter(order_item__order=order, download_count__gt=0)
               .values_list('product_id', flat=True))


def delivery_fee_refunded(order):
    return order.refunds.filter(status=Refund.COMPLETED, include_delivery=True).exists()


def customer_refund_status(order, now=None):
    """(can_request, reason_if_not). The order page uses this to show or explain the button."""
    if order.status not in REFUNDABLE_STATES:
        return False, ''
    if open_refund(order):
        return False, 'Your refund request is being looked at.'
    if order.status in (Order.DELIVERED, Order.COMPLETED):
        window = ShopSettings.load().refund_window_days
        delivered = order.delivered_at or order.completed_at or order.paid_at
        if delivered and (now or timezone.now()) > delivered + timedelta(days=window):
            return False, (f'Refunds can be requested within {window} day{"s" if window != 1 else ""} of delivery. '
                           'Contact us if something is wrong.')
    if not customer_refundable_items(order):
        return False, 'Everything in this order has already been refunded or downloaded.'
    return True, ''


def customer_refundable_items(order):
    """{order_item id: units} the customer may ask for. Downloads that were opened are not refundable online."""
    remaining = remaining_quantities(order)
    downloaded = downloaded_product_ids(order)
    return {item.pk: remaining.get(item.pk, 0) for item in order.items.all()
            if remaining.get(item.pk, 0) > 0 and not (item.kind == Product.KIND_DIGITAL and
                                                       item.product_id in downloaded)}


def delivery_paid(order):
    """The delivery fee the customer actually paid (a free-delivery code takes it off)."""
    items_discount = sum((item.discount for item in order.items.all()), Decimal('0'))
    return max(order.delivery_fee - (order.discount_total - items_discount), Decimal('0'))


def quote(order, lines, include_delivery):
    """What was paid for these lines (plus delivery if asked), never more than what is left to refund."""
    amount = sum((item.paid_for(qty) for item, qty in lines), Decimal('0'))
    if include_delivery and not delivery_fee_refunded(order):
        amount += delivery_paid(order)
    return min(amount, order.refundable_total)


def _resolve_lines(order, raw_lines, allowed):
    """raw_lines: [{'item': id, 'quantity': n}] → [(OrderItem, n)], checked against `allowed`."""
    items = {item.pk: item for item in order.items.all()}
    lines, seen = [], set()
    for raw in raw_lines or []:
        try:
            pk, qty = int(raw.get('item')), int(raw.get('quantity', 0))
        except (TypeError, ValueError, AttributeError):
            raise OrderError('Choose the items to refund.', code='invalid_items')
        if qty <= 0:
            continue
        if pk not in items or pk in seen:
            raise OrderError('One of the items is not part of this order.', code='invalid_items')
        if qty > allowed.get(pk, 0):
            raise OrderError(f'You can refund at most {allowed.get(pk, 0)} of "{items[pk].display_title}".',
                             code='too_many', item=pk)
        seen.add(pk)
        lines.append((items[pk], qty))
    return lines


def _whole_order(order, lines):
    remaining = remaining_quantities(order)
    chosen = {item.pk: qty for item, qty in lines}
    return all(chosen.get(pk, 0) >= qty for pk, qty in remaining.items())


def _save_lines(refund, lines):
    refund.items.all().delete()
    RefundItem.objects.bulk_create([
        RefundItem(refund=refund, order_item=item, quantity=qty, amount=item.paid_for(qty)) for item, qty in lines
    ])


# ---------------------------------------------------------------------------
# Customer request
# ---------------------------------------------------------------------------
def request_refund(order, *, lines, reason, details=''):
    """The customer asks for some or all items back. Staff decide; nothing is paid yet."""
    reasons = dict(Refund.REASON_CHOICES)
    if reason not in reasons:
        raise OrderError('Tell us why you would like a refund.', code='reason_required', field='reason')
    if reason == 'OTHER' and not details.strip():
        raise OrderError('Please tell us a little more.', code='details_required', field='details')
    with db_transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        allowed_now, why = customer_refund_status(order)
        if not allowed_now:
            raise OrderError(why or 'This order cannot be refunded online.', code='not_refundable')
        lines = _resolve_lines(order, lines, customer_refundable_items(order))
        if not lines:
            raise OrderError('Choose at least one item.', code='invalid_items')
        # Cancelling everything before it leaves us: the delivery fee comes back too.
        include_delivery = order.status in NOT_YET_DELIVERED and _whole_order(order, lines)
        refund = Refund.objects.create(order=order, requested_by='customer', reason=reason,
                                       details=details.strip()[:2000], include_delivery=include_delivery,
                                       amount=quote(order, lines, include_delivery))
        _save_lines(refund, lines)
        order_service.note(order, f'Refund {refund.code} requested ({reasons[reason]}).', actor=order.user,
                           actor_type='customer')
    from notifications.shop import refund_requested
    refund_requested(refund)
    return refund


# ---------------------------------------------------------------------------
# Staff decisions
# ---------------------------------------------------------------------------
def start_by_staff(order, staff, *, lines, include_delivery, reason='', details=''):
    """Staff open a refund themselves (e.g. a phone call, an item we couldn't supply)."""
    with db_transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        if order.status not in REFUNDABLE_STATES:
            raise OrderError('Only paid orders can be refunded.', code='not_refundable')
        if open_refund(order):
            raise OrderError('This order already has a refund in progress.', code='refund_open')
        lines = _resolve_lines(order, lines, remaining_quantities(order))
        if not lines and not include_delivery:
            raise OrderError('Choose at least one item, or the delivery fee.', code='invalid_items')
        refund = Refund.objects.create(order=order, requested_by='staff', reason=reason, details=details,
                                       include_delivery=include_delivery,
                                       amount=quote(order, lines, include_delivery))
        _save_lines(refund, lines)
        order_service.note(order, f'Refund {refund.code} opened by staff.', actor=staff, actor_type='staff')
    return refund


def approve(refund, staff, *, lines=None, include_delivery=None, amount=None, method=Refund.WALLET, restock=True,
            payout_details='', customer_message=''):
    """
    Accept a refund. Wallet refunds are paid at once; other methods wait for the payout reference.
    `lines` and `include_delivery` let staff adjust what the customer asked for; `amount` may lower the total.
    """
    if method not in dict(Refund.METHOD_CHOICES):
        raise OrderError('Choose how to refund.', code='invalid_method')
    if method != Refund.WALLET and not payout_details.strip() and method != Refund.CASH:
        raise OrderError('Enter where to send the money (number or account).', code='payout_details_required')
    with db_transaction.atomic():
        refund = Refund.objects.select_for_update().select_related('order').get(pk=refund.pk)
        if refund.status != Refund.REQUESTED:
            raise OrderError('This refund has already been decided.', code='already_decided')
        order = Order.objects.select_for_update().get(pk=refund.order_id)
        if lines is not None:
            lines = _resolve_lines(order, lines, remaining_quantities(order, exclude=refund))
            _save_lines(refund, lines)
        else:
            lines = [(line.order_item, line.quantity) for line in refund.items.select_related('order_item')]
        if include_delivery is not None:
            refund.include_delivery = include_delivery
        if not lines and not refund.include_delivery:
            raise OrderError('Choose at least one item, or the delivery fee.', code='invalid_items')
        ceiling = quote(order, lines, refund.include_delivery)
        if amount is not None:
            amount = Decimal(amount)
            if amount <= 0 or amount > ceiling:
                raise OrderError(f'The amount must be between 1 and {ceiling:,.0f}.', code='invalid_amount')
        refund.amount = amount if amount is not None else ceiling
        refund.method, refund.restock = method, restock
        refund.payout_details = payout_details.strip()[:255]
        refund.customer_message = customer_message.strip()
        refund.status = Refund.APPROVED
        refund.decided_at, refund.decided_by = timezone.now(), staff
        refund.save()
        order_service.note(order, f'Refund {refund.code} approved: UGX {refund.amount:,.0f} '
                                  f'{method_phrase(refund)}.', actor=staff, actor_type='staff')
        if method == Refund.WALLET:
            refund = _complete(refund, order, staff)
            completed = True
        else:
            completed = False
    from notifications.shop import refund_approved, refund_issued
    (refund_issued if completed else refund_approved)(refund)
    return refund


def mark_paid(refund, staff, *, reference):
    """Staff paid a mobile money, bank or cash refund by hand."""
    if not reference.strip():
        raise OrderError('Enter the payout reference (transaction or receipt number).', code='reference_required')
    with db_transaction.atomic():
        refund = Refund.objects.select_for_update().get(pk=refund.pk)
        if refund.status != Refund.APPROVED:
            raise OrderError('Only an approved refund can be marked as paid.', code='not_approved')
        order = Order.objects.select_for_update().get(pk=refund.order_id)
        refund.payout_reference = reference.strip()[:100]
        refund = _complete(refund, order, staff)
    from notifications.shop import refund_issued
    refund_issued(refund)
    return refund


def decline(refund, staff, *, reason):
    if not reason.strip():
        raise OrderError('Tell the customer why.', code='reason_required')
    with db_transaction.atomic():
        refund = Refund.objects.select_for_update().get(pk=refund.pk)
        if refund.status not in Refund.OPEN_STATES:
            raise OrderError('This refund has already been decided.', code='already_decided')
        refund.status = Refund.DECLINED
        refund.decline_reason = reason.strip()
        refund.decided_at, refund.decided_by = timezone.now(), staff
        refund.save()
        order_service.note(refund.order, f'Refund {refund.code} declined.', actor=staff, actor_type='staff')
    from notifications.shop import refund_declined
    refund_declined(refund)
    return refund


# ---------------------------------------------------------------------------
# Paying out
# ---------------------------------------------------------------------------
def _complete(refund, order, staff):
    """Apply the refund to the order (stock, downloads, status) and pay wallet refunds. Caller holds the locks."""
    if refund.amount > order.refundable_total:
        raise OrderError('This would refund more than was paid for the order.', code='over_refund')
    lines = list(refund.items.select_related('order_item__product', 'order_item__variant'))

    if refund.method == Refund.WALLET and refund.amount > 0:
        refund.wallet_entry = Wallet.for_user(order.user).credit(
            refund.amount, 'REFUND', reference=refund.code, note=f'Refund for order {order.code}')

    to_restock = []
    for line in lines:
        item = OrderItem.objects.select_for_update().get(pk=line.order_item_id)
        item.refunded_quantity = min(item.quantity, item.refunded_quantity + line.quantity)
        if item.refunded_quantity >= item.quantity:
            item.fulfilment_status = 'REFUNDED'
        item.save(update_fields=['refunded_quantity', 'fulfilment_status'])
        if item.kind == Product.KIND_DIGITAL:
            LibraryItem.objects.filter(order_item=item, revoked_at__isnull=True).update(
                revoked_at=timezone.now(), revoke_reason=f'Refunded ({refund.code}).')
        elif refund.restock:
            to_restock.append((item, line.quantity))
    _restock(to_restock)

    order.refunded_total += refund.amount
    order.save(update_fields=['refunded_total', 'updated_at'])
    refund.status = Refund.COMPLETED
    refund.completed_at = timezone.now()
    refund.save()

    note = f'Refund {refund.code}: UGX {refund.amount:,.0f} {method_phrase(refund, done=True)}.'
    if refund.payout_reference:
        note += f' Ref {refund.payout_reference}.'
    fully_refunded = not order.items.exclude(fulfilment_status='REFUNDED').exists()
    if fully_refunded and order_service.can_transition(order, Order.REFUNDED):
        order_service.transition(order, Order.REFUNDED, actor=staff, actor_type='staff', note=note)
    else:
        order_service.note(order, note, actor=staff, actor_type='staff')
    return refund


def method_phrase(refund, done=False):
    if refund.method == Refund.WALLET:
        return 'added to the EduMerc wallet' if done else 'to the EduMerc wallet'
    return f'{"sent " if done else ""}by {refund.get_method_display().lower()}'


def _restock(entries):
    if not entries:
        return
    products = {p.pk: p for p in Product.objects.select_for_update()
                .filter(pk__in=sorted({i.product_id for i, _ in entries})).order_by('pk')}
    variants = {v.pk: v for v in ProductVariant.objects.select_for_update()
                .filter(pk__in=sorted({i.variant_id for i, _ in entries if i.variant_id})).order_by('pk')}
    for item, qty in entries:
        product = products[item.product_id]
        if not product.track_stock:
            continue
        holder = variants.get(item.variant_id) if item.variant_id else product
        if holder is None:
            continue
        holder.stock += qty
        holder.save(update_fields=['stock'])
