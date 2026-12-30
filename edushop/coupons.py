"""
Coupon rules: whether a code can be used on this cart or checkout, and how much it takes off.

The discount is shared out across the eligible lines (so a later refund of one line
gives back what was actually paid for it). Free-delivery codes take the delivery fee off.
"""
from decimal import ROUND_DOWN, Decimal

from django.utils import timezone

from notifications.format import fmt_date, money

from .models import Category, ClubProduct, Coupon, Order

ZERO = Decimal('0')
ONE = Decimal('1')
SOLD_STATES = Order.PAID_STATES + (Order.REFUNDED,)


class CouponError(Exception):
    def __init__(self, message, code='invalid_coupon'):
        super().__init__(message)
        self.message = message
        self.code = code


def normalise(code):
    return (code or '').strip().upper().replace(' ', '')


def find(code):
    code = normalise(code)
    if not code:
        raise CouponError('Enter a code.', code='coupon_required')
    coupon = Coupon.objects.filter(code=code).prefetch_related('categories', 'clubs', 'schools').first()
    if coupon is None or not coupon.is_active:
        raise CouponError(f"We don't recognise the code {code}. Check the spelling and try again.",
                          code='coupon_unknown')
    return coupon


def _uses(coupon, user=None, exclude_order=None):
    orders = Order.objects.filter(coupon=coupon).exclude(status=Order.CANCELLED)
    if user is not None:
        orders = orders.filter(user=user)
    if exclude_order is not None:
        orders = orders.exclude(pk=exclude_order.pk)
    return orders.count()


def _eligible_product_ids(coupon, product_ids):
    """Products in the cart this code applies to, or None when it applies to everything."""
    ids = set(product_ids)
    categories = list(coupon.categories.all())
    clubs = list(coupon.clubs.all())
    if not categories and not clubs:
        return None
    eligible = set()
    if categories:
        allowed = set()
        for category in categories:
            allowed |= set(category.descendant_ids())
        from .models import Product
        eligible |= set(Product.objects.filter(pk__in=ids, category_id__in=allowed).values_list('pk', flat=True))
    if clubs:
        eligible |= set(ClubProduct.objects.filter(club__in=clubs, product_id__in=ids)
                        .values_list('product_id', flat=True))
    return eligible


def scope_label(coupon):
    names = [c.name for c in coupon.categories.all()] + [c.name for c in coupon.clubs.all()]
    if not names:
        return ''
    return names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' and ' + names[-1]


def evaluate(coupon, user, lines, *, delivery=None, exclude_order=None, now=None):
    """
    lines: payable cart lines (unit_price, quantity, product_id, pk).
    delivery: None in the cart (not chosen yet), else {'method', 'school_id', 'fee'}.
    Returns {'items': discount on items, 'delivery': discount on delivery, 'allocations': {line pk: amount},
             'note': text for the customer}. Raises CouponError with a message the customer can act on.
    """
    now = now or timezone.now()
    if coupon.starts_at and now < coupon.starts_at:
        raise CouponError(f'The code {coupon.code} starts on {fmt_date(coupon.starts_at.date())}.',
                          code='coupon_not_started')
    if coupon.ends_at and now >= coupon.ends_at:
        raise CouponError(f'Sorry, the code {coupon.code} expired on {fmt_date(coupon.ends_at.date())}.',
                          code='coupon_expired')
    if coupon.usage_limit is not None and _uses(coupon, exclude_order=exclude_order) >= coupon.usage_limit:
        raise CouponError(f'Sorry, the code {coupon.code} has been fully used.', code='coupon_used_up')
    if user is not None:
        if coupon.per_customer_limit is not None and \
                _uses(coupon, user=user, exclude_order=exclude_order) >= coupon.per_customer_limit:
            raise CouponError(f"You've already used the code {coupon.code}.", code='coupon_already_used')
        if coupon.first_order_only and Order.objects.filter(user=user, status__in=SOLD_STATES) \
                .exclude(pk=getattr(exclude_order, 'pk', None)).exists():
            raise CouponError(f'The code {coupon.code} is for first orders only.', code='coupon_first_order')

    subtotal = sum((line.unit_price * line.quantity for line in lines), ZERO)
    if coupon.min_subtotal and subtotal < coupon.min_subtotal:
        raise CouponError(f'Spend {money(coupon.min_subtotal)} or more to use {coupon.code} '
                          f'({money(coupon.min_subtotal - subtotal)} to go).', code='coupon_min_spend')

    schools = list(coupon.schools.all())
    note = ''
    if schools:
        names = ', '.join(s.name for s in schools)
        if delivery is None:
            note = f'For delivery to {names}.'
        elif delivery.get('method') != Order.SCHOOL or delivery.get('school_id') not in {s.pk for s in schools}:
            raise CouponError(f'The code {coupon.code} is only for delivery to {names}.', code='coupon_school')

    eligible_ids = _eligible_product_ids(coupon, [line.product_id for line in lines])
    eligible = [line for line in lines if eligible_ids is None or line.product_id in eligible_ids]
    if not eligible and coupon.kind != Coupon.FREE_DELIVERY:
        raise CouponError(f'The code {coupon.code} is for {scope_label(coupon)} only. '
                          'Nothing in your cart qualifies.', code='coupon_no_items')

    items_discount, delivery_discount = ZERO, ZERO
    eligible_total = sum((line.unit_price * line.quantity for line in eligible), ZERO)
    if coupon.kind == Coupon.PERCENT:
        items_discount = (eligible_total * coupon.value / 100).quantize(ONE, ROUND_DOWN)
        if coupon.max_discount is not None:
            items_discount = min(items_discount, coupon.max_discount)
    elif coupon.kind == Coupon.FIXED:
        items_discount = min(coupon.value, eligible_total).quantize(ONE, ROUND_DOWN)
    else:
        if delivery is None:
            note = (note + ' ' if note else '') + 'Free delivery is applied at checkout.'
        else:
            delivery_discount = Decimal(delivery.get('fee') or 0)
            if not delivery_discount:
                note = (note + ' ' if note else '') + 'This order already has free delivery.'

    return {'items': items_discount, 'delivery': delivery_discount,
            'allocations': allocate(eligible, items_discount), 'note': note.strip()}


def allocate(lines, amount):
    """Share a discount across lines in proportion to their value, in whole shillings."""
    total = sum((line.unit_price * line.quantity for line in lines), ZERO)
    if not amount or not total:
        return {}
    shares = {line.pk: (amount * line.unit_price * line.quantity / total).quantize(ONE, ROUND_DOWN)
              for line in lines}
    leftover = amount - sum(shares.values())
    if leftover:
        biggest = max(lines, key=lambda line: line.unit_price * line.quantity)
        shares[biggest.pk] += leftover
    return shares


def describe(coupon):
    if coupon.description:
        return coupon.description
    if coupon.kind == Coupon.PERCENT:
        text = f'{coupon.value.normalize():f}% off'
    elif coupon.kind == Coupon.FIXED:
        text = f'{money(coupon.value)} off'
    else:
        text = 'Free delivery'
    scope = scope_label(coupon)
    return f'{text} {scope.lower()}' if scope else text


def apply_to_cart(cart, lines, user, *, delivery=None, exclude_order=None):
    """The cart's coupon, evaluated. Returns (result or None, info for the API)."""
    if not cart.coupon_code:
        return None, None
    try:
        coupon = find(cart.coupon_code)
        result = evaluate(coupon, user, lines, delivery=delivery, exclude_order=exclude_order)
    except CouponError as error:
        return None, {'code': normalise(cart.coupon_code), 'valid': False, 'error': error.message,
                      'error_code': error.code}
    result['coupon'] = coupon
    return result, {'code': coupon.code, 'valid': True, 'description': describe(coupon), 'note': result['note'],
                    'discount': f'{result["items"] + result["delivery"]:.2f}',
                    'free_delivery': coupon.kind == Coupon.FREE_DELIVERY}
