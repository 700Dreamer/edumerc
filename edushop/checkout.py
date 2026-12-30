"""
Checkout: delivery choices and fees, the priced quote, placing the order
(stock reserved, wallet part taken) and starting its payment.
"""
import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction as db_transaction
from django.utils import timezone

from edupedia.models import School
from payments.models import InsufficientFunds, Wallet
from payments.services import pay_with_wallet, settle_before_retry, start_payment

from . import cart as cart_rules
from . import orders as order_service
from .models import Address, Cart, DeliveryZone, Order, OrderItem, PickupPoint, Product, ShopSettings

PHONE_RE = re.compile(r'^\+?[0-9 ()-]{9,20}$')


class CheckoutError(order_service.OrderError):
    pass


def money(value):
    return f'{value:.2f}'


def wallet_balance(user):
    wallet = Wallet.objects.filter(user=user).first()
    return wallet.balance if wallet else Decimal('0')


def needs_delivery(lines):
    return any(line.product.kind != Product.KIND_DIGITAL for line in lines
               if line.state['status'] not in cart_rules.NOT_PAYABLE)


def delivery_options(user, subtotal=None):
    settings_row = ShopSettings.load()
    return {
        'zones': [
            {'id': z.id, 'name': z.name, 'description': z.description, 'fee': money(z.fee),
             'free_over': money(z.free_over) if z.free_over is not None else None, 'eta': z.eta,
             'fee_now': money(z.fee_for(subtotal)) if subtotal is not None else None}
            for z in DeliveryZone.objects.filter(is_active=True)
        ],
        'pickup_points': [
            {'id': p.id, 'name': p.name, 'address': p.address, 'opening_hours': p.opening_hours,
             'phone': p.phone, 'fee': money(p.fee)}
            for p in PickupPoint.objects.filter(is_active=True)
        ],
        'school': {
            'enabled': settings_row.school_delivery_enabled,
            'fee': money(settings_row.school_delivery_fee),
            'free_over': money(settings_row.school_delivery_free_over)
            if settings_row.school_delivery_free_over is not None else None,
            'fee_now': money(settings_row.school_fee_for(subtotal)) if subtotal is not None else None,
            'eta': settings_row.school_delivery_eta,
            'schools': [{'id': s.id, 'name': s.name, 'location': s.location}
                        for s in School.objects.order_by('name')] if settings_row.school_delivery_enabled else [],
        },
    }


def pending_order_for(user):
    return Order.objects.filter(user=user, status=Order.PENDING_PAYMENT).order_by('-created_at').first()


# ---------------------------------------------------------------------------
# Reading the customer's delivery choice
# ---------------------------------------------------------------------------
def _id(value):
    return int(value) if str(value or '').isdigit() else None


def resolve_delivery(user, data, subtotal, delivery_needed):
    """
    Work out the delivery details and fee from the request. Returns
    (details dict for the order, fee, errors dict).
    """
    errors = {}
    contact_phone = (data.get('contact_phone') or '').strip()
    if not delivery_needed:
        if contact_phone and not PHONE_RE.match(contact_phone):
            errors['contact_phone'] = 'Enter a valid phone number.'
        return {'delivery_method': Order.NO_DELIVERY, 'contact_phone': contact_phone}, Decimal('0'), errors

    method = (data.get('delivery_method') or '').upper()
    details = {'delivery_method': method}
    fee = Decimal('0')

    if method == Order.DELIVERY:
        address = None
        if _id(data.get('address_id')):
            address = Address.objects.filter(pk=_id(data['address_id']), user=user).select_related('zone').first()
            if address is None:
                errors['address_id'] = 'Choose one of your saved addresses.'
        else:
            raw = data.get('address') or {}
            address = Address(
                user=user, label=(raw.get('label') or '').strip()[:50],
                recipient_name=(raw.get('recipient_name') or '').strip()[:150],
                phone=(raw.get('phone') or '').strip()[:30],
                zone=DeliveryZone.objects.filter(pk=_id(raw.get('zone_id')), is_active=True).first(),
                address_line=(raw.get('address_line') or '').strip()[:255],
                landmark=(raw.get('landmark') or '').strip()[:255],
            )
            if not address.recipient_name:
                errors['address.recipient_name'] = "Enter the recipient's name."
            if not PHONE_RE.match(address.phone):
                errors['address.phone'] = 'Enter a valid phone number.'
            if not address.address_line:
                errors['address.address_line'] = 'Enter the street or area.'
            if address.zone is None:
                errors['address.zone_id'] = 'Choose a delivery area.'
            address._save_requested = bool(raw.get('save'))
            address._make_default = bool(raw.get('is_default'))
        if address is not None:
            zone = address.zone
            if zone is None or not zone.is_active:
                if 'address.zone_id' not in errors:
                    errors['address_id'] = 'We no longer deliver to this address\'s area. Choose another area.'
            else:
                # The fee is known once the area is, even if other fields still need fixing.
                fee = zone.fee_for(subtotal)
                details.update(delivery_zone=zone, delivery_place=zone.name, delivery_eta=zone.eta,
                               recipient_name=address.recipient_name, recipient_phone=address.phone,
                               address_line=address.address_line, landmark=address.landmark,
                               _address=address)
                contact_phone = contact_phone or address.phone

    elif method == Order.PICKUP:
        point = PickupPoint.objects.filter(pk=_id(data.get('pickup_point_id')), is_active=True).first()
        if point is None:
            errors['pickup_point_id'] = 'Choose a pickup point.'
        else:
            fee = point.fee
            details.update(pickup_point=point, delivery_place=point.name, address_line=point.address,
                           delivery_eta=point.opening_hours)

    elif method == Order.SCHOOL:
        options = ShopSettings.load()
        if not options.school_delivery_enabled:
            errors['delivery_method'] = 'Delivery to schools is not available right now.'
        else:
            school = School.objects.filter(pk=_id(data.get('school_id'))).first()
            if school is None:
                errors['school_id'] = 'Choose the school.'
            learner = (data.get('learner_name') or '').strip()
            learner_class = (data.get('learner_class') or '').strip()
            if not learner:
                errors['learner_name'] = "Enter the learner's name."
            if not learner_class:
                errors['learner_class'] = "Enter the learner's class."
            if not errors:
                fee = options.school_fee_for(subtotal)
                details.update(school=school, delivery_place=school.name, address_line=school.location,
                               learner_name=learner[:150], learner_class=learner_class[:50],
                               delivery_eta=options.school_delivery_eta)
    else:
        errors['delivery_method'] = 'Choose how you would like to receive your order.'

    if not contact_phone:
        errors.setdefault('contact_phone', 'Enter a phone number we can reach you on.')
    elif not PHONE_RE.match(contact_phone):
        errors['contact_phone'] = 'Enter a valid phone number.'
    details['contact_phone'] = contact_phone
    return details, fee, errors


# ---------------------------------------------------------------------------
# Quote (no side effects)
# ---------------------------------------------------------------------------
def build_quote(user, data):
    cart = cart_rules.get_cart(user)
    lines = cart_rules.cart_lines(cart)
    summary = cart_rules.summarize(cart, lines)
    delivery_needed = needs_delivery(lines)
    details, fee, errors = resolve_delivery(user, data, summary['subtotal'], delivery_needed)
    coupon_result, coupon_info = None, summary['coupon']
    if cart.coupon_code:
        from .coupons import apply_to_cart
        payable = [item for item in lines if item.state['status'] not in cart_rules.NOT_PAYABLE]
        method = details.get('delivery_method')
        delivery = {'method': method, 'fee': fee,
                    'school_id': getattr(details.get('school'), 'pk', None)} if method else None
        coupon_result, coupon_info = apply_to_cart(cart, payable, user, delivery=delivery)
        if coupon_info and not coupon_info['valid']:
            errors['coupon'] = coupon_info['error'] + ' Remove the code to continue without it.'
    items_discount = coupon_result['items'] if coupon_result else Decimal('0')
    delivery_discount = coupon_result['delivery'] if coupon_result else Decimal('0')
    total = summary['subtotal'] - items_discount + fee - delivery_discount
    balance = wallet_balance(user)
    use_wallet = bool(data.get('use_wallet'))
    wallet_part = min(balance, total) if use_wallet else Decimal('0')
    return {
        'summary': summary,
        'lines': lines,
        'details': details,
        'errors': errors,
        'delivery_needed': delivery_needed,
        'subtotal': summary['subtotal'],
        'savings': summary['savings'],
        'discount_total': items_discount + delivery_discount,
        'delivery_discount': delivery_discount,
        'coupon': coupon_info,
        'coupon_result': coupon_result,
        'delivery_fee': fee,
        'total': total,
        'wallet_balance': balance,
        'wallet_applied': wallet_part,
        'amount_due': total - wallet_part,
    }


def quote_response(quote):
    details = quote['details']
    return {
        'subtotal': money(quote['subtotal']),
        'savings': money(quote['savings']),
        'discount_total': money(quote['discount_total']),
        'delivery_discount': money(quote['delivery_discount']),
        'coupon': quote['coupon'],
        'delivery_fee': money(quote['delivery_fee']),
        'total': money(quote['total']),
        'wallet_balance': money(quote['wallet_balance']),
        'wallet_applied': money(quote['wallet_applied']),
        'amount_due': money(quote['amount_due']),
        'delivery_needed': quote['delivery_needed'],
        'delivery': {
            'method': details.get('delivery_method'),
            'place': details.get('delivery_place', ''),
            'eta': details.get('delivery_eta', ''),
        },
        'errors': quote['errors'],
        'warnings': quote['summary']['warnings'],
        'can_place': quote['summary']['can_checkout'] and not quote['errors'],
    }


# ---------------------------------------------------------------------------
# Placing the order
# ---------------------------------------------------------------------------
def close_previous_pending(user):
    """
    A new checkout replaces any unpaid order (it would hold the same items).
    Check each with PesaPal first, in case it was paid after all.
    """
    for previous in Order.objects.filter(user=user, status=Order.PENDING_PAYMENT).select_related('transaction'):
        if settle_before_retry(previous.transaction):
            previous.refresh_from_db()
            raise CheckoutError(f'Your earlier order {previous.code} has just been paid, so these items are '
                                'already on their way. Check your orders before buying again.',
                                code='previous_order_paid', status=409, order_code=previous.code)
        order_service.cancel_unpaid(previous, reason='Replaced by a newer checkout.', actor=user,
                                    actor_type='customer', notify=False)


def place_order(user, data):
    close_previous_pending(user)

    with db_transaction.atomic():
        Cart.objects.select_for_update().filter(user=user).first()
        quote = build_quote(user, data)
        lines = quote['lines']
        if not lines:
            raise CheckoutError('Your cart is empty.', code='empty_cart')
        for item in lines:
            status = item.state['status']
            if status == cart_rules.UNAVAILABLE:
                raise CheckoutError(f'"{item.product.title}" is no longer available. Please remove it from your cart.',
                                    code='unavailable', cart_item=item.pk)
            if status == cart_rules.OWNED:
                raise CheckoutError(f'You already own "{item.product.title}". Remove it from your cart; '
                                    'it is in My Library.', code='owned', cart_item=item.pk)
            if status in (cart_rules.OUT_OF_STOCK, cart_rules.INSUFFICIENT_STOCK):
                available = item.state['available']
                raise CheckoutError(f'Only {available} of "{item.product.title}" left in stock. '
                                    'Please update your cart.', code='insufficient_stock', cart_item=item.pk,
                                    available=available)
        if quote['errors']:
            raise CheckoutError('Please check your delivery details.', code='invalid_details',
                                fields=quote['errors'])
        expected = data.get('expected_total')
        if expected not in (None, ''):
            try:
                changed = Decimal(str(expected)) != quote['total']
            except (InvalidOperation, ValueError):
                changed = True
            if changed:
                raise CheckoutError('Some prices changed since you opened checkout. Please review your order.',
                                    code='price_changed', status=409, total=money(quote['total']))

        details = dict(quote['details'])
        address = details.pop('_address', None)
        if address is not None and address.pk is None and getattr(address, '_save_requested', False):
            if address._make_default or not Address.objects.filter(user=user).exists():
                Address.objects.filter(user=user, is_default=True).update(is_default=False)
                address.is_default = True
            address.save()

        hold = ShopSettings.load().order_hold_minutes
        order = Order.objects.create(
            user=user,
            subtotal=quote['subtotal'],
            delivery_fee=quote['delivery_fee'],
            discount_total=quote['discount_total'],
            total_price=quote['total'],
            coupon=quote['coupon_result']['coupon'] if quote['coupon_result'] else None,
            coupon_code=quote['coupon_result']['coupon'].code if quote['coupon_result'] else '',
            contact_name=user.get_full_name() or user.username,
            contact_email=user.email or '',
            notes=(data.get('notes') or '').strip()[:2000],
            hold_expires_at=timezone.now() + timedelta(minutes=hold),
            **details,
        )
        payable = [item for item in lines if item.state['status'] not in cart_rules.NOT_PAYABLE]
        shares = quote['coupon_result']['allocations'] if quote['coupon_result'] else {}
        OrderItem.objects.bulk_create([
            OrderItem(order=order, product=item.product, variant=item.variant, title=item.product.title,
                      sku=(item.variant.sku if item.variant and item.variant.sku else item.product.sku) or '',
                      kind=item.product.kind, variant_name=item.variant.name if item.variant else '',
                      quantity=item.quantity, price=item.unit_price, discount=shares.get(item.pk, 0))
            for item in payable
        ])
        order_service.take_stock(order_service.order_lines(order))
        order.stock_held = True
        order.save(update_fields=['stock_held'])
        order_service.record(order, '', Order.PENDING_PAYMENT, actor=user, actor_type='customer',
                             note='Order placed.')
        paid_in_full = _apply_wallet(order, bool(data.get('use_wallet')))

    if paid_in_full:
        order.refresh_from_db()
        return order, None
    return order, _start_gateway_payment(order)


def _apply_wallet(order, use_wallet):
    """Use the wallet for the order. Returns True if that paid it in full."""
    if not use_wallet:
        return False
    balance = wallet_balance(order.user)
    if balance <= 0:
        return False
    due = order.amount_due
    try:
        if balance >= due:
            def link(txn):
                order.wallet_applied += due
                order.transaction = txn
                order.save(update_fields=['wallet_applied', 'transaction', 'updated_at'])
                order.payment_attempts.add(txn)

            pay_with_wallet(order.user, due, f'Order {order.code}', 'SHOP', 'EDM', link=link)
            return True
        order_service.take_from_wallet(order, balance)
    except InsufficientFunds:
        raise CheckoutError('Your wallet balance changed. Please try again.', code='wallet_changed', status=409)
    return False


def _start_gateway_payment(order):
    def link(txn):
        order.transaction = txn
        order.save(update_fields=['transaction', 'updated_at'])
        order.payment_attempts.add(txn)

    count = order.items.count()
    _, result = start_payment(
        user=order.user,
        amount=order.amount_due,
        description=f"Order {order.code} – {count} item{'s' if count != 1 else ''}",
        transaction_type='SHOP',
        ref_prefix='EDM',
        link=link,
    )
    return result


def pay_order(order, use_wallet=False):
    """Start (or restart) payment for an unpaid order. Returns (order, gateway result or None)."""
    if order.status != Order.PENDING_PAYMENT:
        if order.is_paid:
            raise CheckoutError('This order has already been paid.', code='already_paid')
        raise CheckoutError('This order was cancelled. Use "Buy again" to order the items again.',
                            code='cancelled', status=410)
    if settle_before_retry(order.transaction):
        raise CheckoutError('This order has already been paid.', code='already_paid')
    order.refresh_from_db()
    if order.hold_expires_at and order.hold_expires_at <= timezone.now():
        order_service.cancel_unpaid(order, reason='Not paid in time; the items were released.')
        raise CheckoutError('This order was not paid in time and has been cancelled. Use "Buy again" to '
                            'order the items again.', code='expired', status=410)
    with db_transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        paid_in_full = _apply_wallet(order, use_wallet)
    order.refresh_from_db()
    if paid_in_full:
        return order, None
    return order, _start_gateway_payment(order)


def reorder(user, order):
    """
    Put an order's items back in the cart, topping up lines already there to
    the ordered quantity rather than adding on top. Returns what was skipped.
    """
    skipped = []
    for item in order.items.select_related('product', 'variant'):
        try:
            cart_rules.top_up(user, item.product_id, item.variant_id, item.quantity)
        except cart_rules.CartError as error:
            skipped.append({'title': item.display_title, 'reason': error.message})
    return skipped
