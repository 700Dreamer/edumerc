"""
Shop order emails: what the customer and the staff hear at each step of an order.

edushop.orders calls order_status_changed() on every status change; the payment
code calls payment_not_completed() when an attempt fails. Each email has a
dedupe key, so a repeated IPN or a retried job never sends it twice.
"""
import logging

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from .format import absolute_media, admin_url, display_name, first_name, fmt_date, fmt_day, fmt_time, frontend, money
from .mailer import Mailer

logger = logging.getLogger(__name__)

METHOD_SHORT = {'DELIVERY': 'Delivery', 'PICKUP': 'Pickup', 'SCHOOL': 'School delivery', 'NONE': 'Downloads'}


# ---------------------------------------------------------------------------
# Building blocks
# ---------------------------------------------------------------------------
def order_url(order):
    return frontend(f'/edushop/orders/{order.code}')


def product_image(item):
    product = item.product
    image = product.image or next((img.image for img in product.images.all()[:1]), None)
    try:
        return absolute_media(image.url) if image else ''
    except Exception:
        return ''


def item_rows(order, *, for_staff=False):
    rows = []
    for item in order.items.select_related('product').prefetch_related('product__images'):
        digital = item.kind == 'DIGITAL'
        rows.append({
            'image': product_image(item),
            'name': item.title or item.product.title,
            'meta': f'Size {item.variant_name}' if item.variant_name and not item.variant_name.lower().startswith('size')
            else item.variant_name,
            'highlight': for_staff and bool(item.variant_name),
            'tag': 'Download' if digital else '',
            'note': f'SKU {item.sku}' if for_staff and item.sku else '',
            'qty': item.quantity,
            'unit': money(item.price),
            'total': money(item.line_total),
        })
    return rows


def money_rows(order, *, paid=True):
    rows = [{'label': 'Items', 'value': money(order.subtotal)}]
    if order.delivery_method != 'NONE':
        fee = 'Free' if not order.delivery_fee else money(order.delivery_fee)
        rows.append({'label': 'Delivery' if order.delivery_method != 'PICKUP' else 'Pickup', 'value': fee})
    if order.discount_total:
        label = f'Discount ({order.coupon_code})' if order.coupon_code else 'Discount'
        rows.append({'label': label, 'value': f'− {money(order.discount_total)}', 'tone': 'good'})
    if order.wallet_applied:
        rows.append({'label': 'From your wallet', 'value': money(order.wallet_applied)})
    rows.append({'rule': True})
    if paid:
        rows.append({'total': True, 'label': 'Total paid', 'value': money(order.total_price), 'tone': 'good'})
    else:
        rows.append({'total': True, 'label': 'Left to pay', 'value': money(order.amount_due)})
    return rows


def delivery_sentence(order):
    """Where the order is going, as part of a sentence: 'for delivery to Kampala Central'."""
    if order.delivery_method == 'PICKUP':
        return f'for collection at {order.delivery_place}'
    if order.delivery_method == 'SCHOOL':
        return f'for delivery to {order.delivery_place}'
    if order.delivery_method == 'DELIVERY':
        return f'for delivery to {order.delivery_place}' if order.delivery_place else 'for delivery'
    return ''


def delivery_rows(order, *, for_staff=False):
    method = order.delivery_method
    if method == 'NONE':
        return []
    rows = [{'label': 'Method', 'value': order.get_delivery_method_display(), 'strong': True}]
    if method == 'PICKUP':
        point = order.pickup_point
        rows.append({'label': 'Pickup point', 'value': order.delivery_place})
        if point and point.address:
            rows.append({'label': 'Address', 'value': point.address})
        if point and point.opening_hours:
            rows.append({'label': 'Opening hours', 'value': point.opening_hours})
    elif method == 'SCHOOL':
        rows.append({'label': 'School', 'value': order.delivery_place})
        if order.learner_name:
            learner = order.learner_name + (f', {order.learner_class}' if order.learner_class else '')
            rows.append({'label': 'For', 'value': learner, 'strong': for_staff})
    else:
        rows.append({'label': 'Area', 'value': order.delivery_place})
        if order.address_line:
            rows.append({'label': 'Address', 'value': order.address_line, 'sub': order.landmark})
    if order.recipient_name or order.recipient_phone:
        who = ' · '.join(x for x in (order.recipient_name, order.recipient_phone) if x)
        rows.append({'label': 'Recipient' if method != 'PICKUP' else 'Collected by', 'value': who})
    if order.delivery_eta and method != 'PICKUP':
        rows.append({'label': 'Expected', 'value': order.delivery_eta})
    if for_staff and order.notes:
        rows.append({'label': 'Customer note', 'value': order.notes, 'strong': True})
    return rows


def steps(order, now):
    """The order's journey, with 'now' marking where it is."""
    if order.delivery_method == 'PICKUP':
        journey = [('PAID', 'Paid'), ('PROCESSING', 'Being prepared'), ('READY_FOR_PICKUP', 'Ready to collect'),
                   ('DELIVERED', 'Collected')]
    elif order.delivery_method == 'SCHOOL':
        journey = [('PAID', 'Paid'), ('PROCESSING', 'Being prepared'), ('OUT_FOR_DELIVERY', 'On the way to school'),
                   ('DELIVERED', 'Delivered to school')]
    else:
        journey = [('PAID', 'Paid'), ('PROCESSING', 'Being prepared'), ('OUT_FOR_DELIVERY', 'On the way'),
                   ('DELIVERED', 'Delivered')]
    keys = [key for key, _ in journey]
    position = keys.index(now) if now in keys else 0
    notes = {
        'PROCESSING': 'We check and pack every item.',
        'OUT_FOR_DELIVERY': 'Our rider calls before arriving.' if order.delivery_method == 'DELIVERY'
        else 'Handed to the school office.',
        'READY_FOR_PICKUP': 'We email you as soon as it is packed.',
    }
    result = []
    for index, (key, title) in enumerate(journey):
        state = 'done' if index < position else ('now' if index == position else 'next')
        result.append({'title': title, 'state': state, 'note': notes.get(key, '') if state != 'done' else ''})
    return result


def base(order):
    user = order.user
    return {
        'name': first_name(user, order.contact_name),
        'code': order.code,
        'order_url': order_url(order),
        'items': item_rows(order),
        'money_rows': money_rows(order, paid=order.is_paid),
        'delivery_rows': delivery_rows(order),
        'delivery_sentence': delivery_sentence(order),
        'eta': order.delivery_eta if order.delivery_method not in ('NONE', 'PICKUP') else '',
        'total': money(order.total_price),
        'paid_amount': money(order.total_price - order.wallet_applied if order.wallet_applied else order.total_price),
        'method': order.delivery_method,
        'place': order.delivery_place,
        'learner_name': order.learner_name,
        'learner_class': order.learner_class,
        'recipient_phone': order.recipient_phone or order.contact_phone,
        'has_downloads': order.items.filter(kind='DIGITAL').exists(),
        'downloads_only': order.delivery_method == 'NONE',
        'library_url': frontend('/profile?tab=library'),
        'shop_url': frontend('/edushop'),
        'button': {'text': 'Track your order', 'url': order_url(order)},
    }


def receipt_attachment(order):
    return [{'type': 'receipt', 'transaction': str(order.transaction_id)}] if order.transaction_id else []


def send_customer(event_key, order, context, *, dedupe_key, attachments=None, dedupe_hours=None):
    to = order.contact_email or order.user.email
    return Mailer.send(event_key, to, context, user=order.user, about=order, dedupe_key=dedupe_key,
                       dedupe_hours=dedupe_hours, attachments=attachments)


def staff_note_from(note, actor_type):
    """Notes typed by staff when moving an order are shown to the customer."""
    return note if actor_type == 'staff' and note else ''


# ---------------------------------------------------------------------------
# Status changes
# ---------------------------------------------------------------------------
def order_status_changed(order, previous, new, *, actor_type='system', note=''):
    try:
        handler = {
            'PAID': order_paid,
            'PROCESSING': order_preparing,
            'READY_FOR_PICKUP': order_ready_for_pickup,
            'OUT_FOR_DELIVERY': order_out_for_delivery,
            'DELIVERED': order_delivered,
            'CANCELLED': order_cancelled,
        }.get(new)
        if handler:
            handler(order, previous=previous, actor_type=actor_type, note=note)
    except Exception:  # an email problem must never block an order change
        logger.exception('Could not prepare the email for order %s (%s -> %s)', order.code, previous, new)


def order_paid(order, *, previous, **_):
    context = base(order)
    context['money_rows'] = money_rows(order, paid=True)
    context['steps'] = steps(order, 'PROCESSING')
    context['reopened'] = previous == 'CANCELLED'
    context['needs_attention'] = order.needs_attention
    if context['downloads_only']:
        context['button'] = {'text': 'Open My Library', 'url': context['library_url']}
    send_customer('customer.order_confirmed', order, context, dedupe_key=f'order_confirmed:{order.pk}',
                  attachments=receipt_attachment(order))
    new_order_for_staff(order)


def order_preparing(order, *, actor_type, note, **_):
    context = base(order)
    context.update(steps=steps(order, 'PROCESSING'), staff_note=staff_note_from(note, actor_type))
    send_customer('customer.order_preparing', order, context, dedupe_key=f'order_preparing:{order.pk}')


def order_ready_for_pickup(order, *, actor_type, note, **_):
    context = base(order)
    point = order.pickup_point
    context.update(
        steps=steps(order, 'READY_FOR_PICKUP'), staff_note=staff_note_from(note, actor_type),
        pickup_rows=[row for row in [
            {'label': 'Pickup point', 'value': order.delivery_place, 'strong': True},
            {'label': 'Address', 'value': point.address} if point and point.address else None,
            {'label': 'Opening hours', 'value': point.opening_hours} if point and point.opening_hours else None,
            {'label': 'Phone', 'value': point.phone} if point and point.phone else None,
        ] if row],
    )
    send_customer('customer.order_ready_for_pickup', order, context, dedupe_key=f'order_ready:{order.pk}')


def order_out_for_delivery(order, *, actor_type, note, **_):
    context = base(order)
    context.update(steps=steps(order, 'OUT_FOR_DELIVERY'), staff_note=staff_note_from(note, actor_type))
    send_customer('customer.order_out_for_delivery', order, context, dedupe_key=f'order_out:{order.pk}')


def order_delivered(order, *, actor_type, note, **_):
    context = base(order)
    delivered_at = order.delivered_at or timezone.now()
    context.update(
        button={'text': 'View your order', 'url': order_url(order)},
        staff_note=staff_note_from(note, actor_type),
        delivered_on=f'{fmt_day(delivered_at)} at {fmt_time(delivered_at)}',
        receipt_rows=[
            {'label': 'Order', 'value': order.code, 'strong': True},
            {'label': 'Receipt', 'value': order.transaction.merchant_reference if order.transaction else '—'},
            {'rule': True},
            *money_rows(order, paid=True),
        ],
    )
    send_customer('customer.order_delivered', order, context, dedupe_key=f'order_delivered:{order.pk}',
                  attachments=receipt_attachment(order))


def order_cancelled(order, *, previous, actor_type, note, **_):
    if previous != 'PENDING_PAYMENT':
        return  # paid orders are cancelled through refunds, which have their own email
    context = base(order)
    context.update(
        who=actor_type, reason=order.cancel_reason,
        wallet_returned=money(getattr(order, 'wallet_returned', 0)) if getattr(order, 'wallet_returned', 0) else '',
        staff_note=staff_note_from(note if note != 'Cancelled by staff.' else '', actor_type),
        button={'text': 'View order', 'url': order_url(order)},
    )
    send_customer('customer.order_cancelled', order, context, dedupe_key=f'order_cancelled:{order.pk}')


# ---------------------------------------------------------------------------
# Payment not completed (failed attempt, or the 1-hour reminder)
# ---------------------------------------------------------------------------
def payment_not_completed(order, *, reason):
    """reason: 'failed' (PesaPal said no) or 'reminder' (no payment after an hour)."""
    if order.status != 'PENDING_PAYMENT':
        return None
    hold = order.hold_expires_at
    if hold and hold <= timezone.now():
        return None
    context = base(order)
    context.update(
        reason=reason,
        amount_due=money(order.amount_due),
        hold_until=f'{fmt_time(hold)}, {fmt_day(hold)}' if hold else '',
        wallet_part=money(order.wallet_applied) if order.wallet_applied else '',
        money_rows=money_rows(order, paid=False),
        button={'text': 'Complete payment', 'url': order_url(order)},
    )
    # One of these per order in 20 hours, whichever comes first.
    return send_customer('customer.payment_not_completed', order, context,
                         dedupe_key=f'order_unpaid:{order.pk}', dedupe_hours=20)


# ---------------------------------------------------------------------------
# Staff
# ---------------------------------------------------------------------------
def staff_link(order):
    return reverse('admin:edushop_order_change', args=[order.pk])


def new_order_for_staff(order):
    txn = order.transaction
    paid_with = 'Wallet' if txn and txn.payment_method == 'WALLET' else (txn.payment_method if txn else '') or 'PesaPal'
    if order.wallet_applied and txn and txn.payment_method != 'WALLET':
        paid_with = f'{paid_with} + wallet ({money(order.wallet_applied)})'
    customer = display_name(order.user)
    context = {
        'code': order.code,
        'customer': customer,
        'customer_email': order.contact_email or order.user.email,
        'contact_phone': order.contact_phone,
        'total': money(order.total_price),
        'paid_with': paid_with,
        'method_short': METHOD_SHORT.get(order.delivery_method, ''),
        'delivery_sentence': delivery_sentence(order),
        'downloads_only': order.delivery_method == 'NONE',
        'items': item_rows(order, for_staff=True),
        'items_title': 'To pack',
        'delivery_rows': delivery_rows(order, for_staff=True),
        'money_rows': money_rows(order, paid=True),
        'needs_attention': order.needs_attention,
        'staff_note': order.staff_note,
        'admin_button': {'text': 'Open the order', 'url': admin_url('admin:edushop_order_change', order.pk)},
    }
    Mailer.send_admin(
        'admin.new_order', context,
        title=f'New order {order.code}: {context["total"]}',
        body=f'{customer} · {context["method_short"]} · {order.items.count()} item(s)',
        link=staff_link(order), about=order, dedupe_key=f'admin_new_order:{order.pk}',
    )


def payment_failing_for_staff(order, attempts):
    context = {
        'code': order.code,
        'customer': display_name(order.user),
        'customer_email': order.contact_email or order.user.email,
        'contact_phone': order.contact_phone,
        'attempts': attempts,
        'amount_due': money(order.amount_due),
        'contact_rows': [row for row in [
            {'label': 'Customer', 'value': display_name(order.user), 'strong': True},
            {'label': 'Phone', 'value': order.contact_phone} if order.contact_phone else None,
            {'label': 'Email', 'value': order.contact_email or order.user.email},
            {'label': 'Amount to pay', 'value': money(order.amount_due)},
        ] if row],
        'items': item_rows(order, for_staff=True),
        'admin_button': {'text': 'Open the order', 'url': admin_url('admin:edushop_order_change', order.pk)},
    }
    Mailer.send_admin(
        'admin.order_payment_failing', context,
        title=f'Order {order.code}: {attempts} failed payment attempts',
        body=f'{context["customer"]} ({context["contact_phone"] or context["customer_email"]}) may need help paying.',
        link=staff_link(order), about=order, dedupe_key=f'admin_payment_failing:{order.pk}',
    )


def low_stock_for_staff(entries):
    """entries: [{'title', 'left', 'product_id'}] that just reached the low-stock level."""
    if not entries:
        return
    limit = settings.SHOP_LOW_STOCK_AT
    rows = [{'name': e['title'], 'meta': 'Sold out' if e['left'] <= 0 else f'{e["left"]} left',
             'highlight': True, 'total': ''} for e in entries]
    names = ', '.join(e['title'] for e in entries[:3]) + (' and more' if len(entries) > 3 else '')
    context = {
        'items': rows, 'items_title': 'Running low', 'limit': limit, 'count': len(entries),
        'admin_button': {'text': 'Open the low-stock list',
                         'url': admin_url('admin:edushop_product_changelist') + '?stock=low'},
    }
    # Once a day per item, however many orders take it below the line.
    key = 'low_stock:' + ','.join(sorted(f'{e["key"]}' for e in entries))
    Mailer.send_admin(
        'admin.low_stock', context,
        title=f'Low stock: {names}', body=f'{len(entries)} item(s) at or below {limit}.',
        link=reverse('admin:edushop_product_changelist') + '?stock=low', dedupe_key=key, dedupe_hours=24,
    )


# ---------------------------------------------------------------------------
# Refunds
# ---------------------------------------------------------------------------
def refund_items(refund):
    rows = []
    for line in refund.items.select_related('order_item__product').prefetch_related('order_item__product__images'):
        item = line.order_item
        rows.append({
            'image': product_image(item),
            'name': item.title or item.product.title,
            'meta': item.variant_name,
            'tag': 'Download' if item.kind == 'DIGITAL' else '',
            'qty': line.quantity,
            'unit': money(item.price),
            'total': money(line.amount),
        })
    return rows


def refund_rows(refund, *, with_method=True):
    order = refund.order
    rows = [{'label': 'Refund', 'value': refund.code, 'strong': True},
            {'label': 'Order', 'value': order.code}]
    if refund.reason:
        rows.append({'label': 'Reason', 'value': refund.get_reason_display()})
    if refund.include_delivery and order.delivery_fee:
        rows.append({'label': 'Delivery fee', 'value': 'Included'})
    if with_method:
        rows.append({'label': 'Refunded to', 'value': refund.get_method_display()})
        if refund.payout_details and refund.method != 'WALLET':
            rows.append({'label': 'Sent to', 'value': refund.payout_details})
        if refund.payout_reference:
            rows.append({'label': 'Reference', 'value': refund.payout_reference})
    rows += [{'rule': True}, {'total': True, 'label': 'Amount', 'value': money(refund.amount), 'tone': 'good'}]
    return rows


def refund_base(refund):
    order = refund.order
    order.refresh_from_db()  # the refund may have just closed the order
    return {
        'name': first_name(order.user, order.contact_name),
        'code': order.code,
        'refund_code': refund.code,
        'amount': money(refund.amount),
        'method_label': refund.get_method_display(),
        'is_wallet': refund.method == 'WALLET',
        'items': refund_items(refund),
        'items_title': 'Items in this refund',
        'whole_order': order.status == 'REFUNDED',
        'customer_message': refund.customer_message,
        'button': {'text': 'View your order', 'url': order_url(order)},
    }


def refund_requested(refund):
    try:
        order = refund.order
        context = refund_base(refund)
        context.update(
            requested_amount=money(refund.amount),
            details_rows=refund_rows(refund, with_method=False),
            customer_words=refund.details,
        )
        send_customer('customer.refund_requested', order, context, dedupe_key=f'refund_requested:{refund.pk}')

        staff = dict(context)
        staff.update(
            customer=display_name(order.user),
            contact_rows=[row for row in [
                {'label': 'Customer', 'value': display_name(order.user), 'strong': True},
                {'label': 'Phone', 'value': order.contact_phone} if order.contact_phone else None,
                {'label': 'Email', 'value': order.contact_email or order.user.email},
                {'label': 'Order status', 'value': order.get_status_display()},
                {'label': 'Paid', 'value': money(order.total_price)},
            ] if row],
            admin_button={'text': 'Review the refund', 'url': admin_url('admin:edushop_refund_change', refund.pk)},
        )
        Mailer.send_admin(
            'admin.refund_requested', staff,
            title=f'Refund request {refund.code} for order {order.code}',
            body=f'{staff["customer"]} asked for {money(refund.amount)}: {refund.get_reason_display()}.',
            link=reverse('admin:edushop_refund_change', args=[refund.pk]), about=refund,
            dedupe_key=f'admin_refund_requested:{refund.pk}',
        )
    except Exception:
        logger.exception('Could not send the refund request emails for %s', refund.code)


def refund_approved(refund):
    try:
        context = refund_base(refund)
        context['details_rows'] = refund_rows(refund)
        send_customer('customer.refund_approved', refund.order, context, dedupe_key=f'refund_approved:{refund.pk}')
    except Exception:
        logger.exception('Could not send the refund approved email for %s', refund.code)


def refund_issued(refund):
    try:
        from payments.models import Wallet
        context = refund_base(refund)
        context['details_rows'] = refund_rows(refund)
        if refund.method == 'WALLET':
            context['wallet_balance'] = money(Wallet.for_user(refund.order.user).balance)
            context['wallet_button'] = {'text': 'Open my wallet', 'url': frontend('/profile?tab=finance')}
        send_customer('customer.refund_issued', refund.order, context, dedupe_key=f'refund_issued:{refund.pk}')
    except Exception:
        logger.exception('Could not send the refund issued email for %s', refund.code)


def refund_declined(refund):
    try:
        context = refund_base(refund)
        context['decline_reason'] = refund.decline_reason
        send_customer('customer.refund_declined', refund.order, context, dedupe_key=f'refund_declined:{refund.pk}')
    except Exception:
        logger.exception('Could not send the refund declined email for %s', refund.code)
