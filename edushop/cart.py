"""
Cart rules in one place: adding, changing and removing lines, and checking
each line against the live catalogue (visibility, stock, price changes).
"""
from decimal import Decimal

from django.db import IntegrityError, transaction

from .models import Cart, CartItem, Product, ProductVariant

OK = 'ok'
PRICE_CHANGED = 'price_changed'
UNAVAILABLE = 'unavailable'
OUT_OF_STOCK = 'out_of_stock'
INSUFFICIENT_STOCK = 'insufficient_stock'
OWNED = 'owned'  # a download already in the customer's library

# Lines in these states must be fixed before checkout.
BLOCKING = {UNAVAILABLE, OUT_OF_STOCK, INSUFFICIENT_STOCK, OWNED}
# These lines can't be bought at all, so they are left out of the totals.
NOT_PAYABLE = {UNAVAILABLE, OUT_OF_STOCK, OWNED}
OWNED_MESSAGE = 'You already own this download. Find it in My Library.'


class CartError(Exception):
    def __init__(self, message, code='invalid', status=400, **extra):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.extra = extra

    def as_response_data(self):
        return {'error': self.message, 'code': self.code, **self.extra}


def get_cart(user):
    cart, _ = Cart.objects.get_or_create(user=user)
    return cart


def cart_lines(cart):
    return list(
        cart.items.select_related('product__category', 'variant')
        .prefetch_related('product__variants')
        .order_by('added_at', 'id')
    )


def parse_quantity(value, default=1):
    if value is None or value == '':
        value = default
    try:
        quantity = int(value)
    except (TypeError, ValueError):
        raise CartError('Quantity must be a whole number.', code='invalid_quantity')
    if quantity < 1:
        raise CartError('Quantity must be at least 1.', code='invalid_quantity')
    if quantity > CartItem.MAX_QUANTITY:
        raise CartError(f'You can order at most {CartItem.MAX_QUANTITY} of one item.', code='invalid_quantity',
                        available=CartItem.MAX_QUANTITY)
    return quantity


def own_held(user, product, variant):
    from .orders import held_quantities
    return held_quantities(user).get((product.pk, variant.pk if variant else None), 0)


def check_stock(product, variant, quantity, held=0):
    available = product.stock_for(variant)
    if available is not None:
        available += held
    if available is None or quantity <= available:
        return
    if available <= 0:
        raise CartError('Sorry, this item is out of stock.', code=OUT_OF_STOCK, available=0)
    raise CartError(f'Only {available} left in stock.', code=INSUFFICIENT_STOCK, available=available)


def max_quantity(item, available):
    if item.product.is_digital:
        return 1
    limit = CartItem.MAX_QUANTITY
    return limit if available is None else max(min(available, limit), 0)


def line_state(item, held=0, owned=False):
    """
    How a cart line compares with the live catalogue right now. held: units of
    this item the customer's own unpaid order is reserving (they count as available).
    owned: the line is a download the customer already has.
    """
    product, variant = item.product, item.variant
    unit_price = item.unit_price
    available = product.stock_for(variant)
    state = {
        'status': OK,
        'message': '',
        'available': None if available is None else available + held,
        'unit_price': unit_price,
        'previous_price': None,
    }
    visible = product.is_active and product.category.is_active
    if not visible or (variant is not None and not variant.is_active) or (variant is None and product.has_variants):
        state.update(status=UNAVAILABLE, message='This item is no longer available.')
        return state
    if owned:
        state.update(status=OWNED, message=OWNED_MESSAGE)
        return state
    available = state['available']
    if available is not None and available <= 0:
        state.update(status=OUT_OF_STOCK, message='Out of stock.')
        return state
    if available is not None and item.quantity > available:
        state.update(status=INSUFFICIENT_STOCK, message=f'Only {available} left. Please lower the quantity.')
        return state
    if item.price_seen is not None and item.price_seen != unit_price:
        went = 'dropped' if unit_price < item.price_seen else 'went up'
        state.update(status=PRICE_CHANGED, previous_price=item.price_seen,
                     message=f'The price {went} since you added it.')
    return state


def summarize(cart, lines=None, held=None):
    """Totals and warnings for the cart, with each line's state attached as item.state."""
    from .library import owned_product_ids
    from .orders import held_quantities

    lines = cart_lines(cart) if lines is None else lines
    if held is None:
        held = held_quantities(cart.user_id and cart.user) if lines else {}
    owned = owned_product_ids(cart.user) if any(item.product.is_digital for item in lines) else set()
    subtotal = Decimal('0')
    savings = Decimal('0')
    item_count = 0
    warnings = []
    for item in lines:
        item.state = line_state(item, held.get((item.product_id, item.variant_id), 0),
                                owned=item.product.is_digital and item.product_id in owned)
        if item.state['status'] in BLOCKING:
            warnings.append({'item': item.pk, 'code': item.state['status'], 'message':
                             f'{item.product.title}: {item.state["message"]}'})
        if item.state['status'] in NOT_PAYABLE:
            continue
        if item.state['status'] == PRICE_CHANGED:
            warnings.append({'item': item.pk, 'code': PRICE_CHANGED, 'message':
                             f'{item.product.title}: {item.state["message"]}'})
        subtotal += item.unit_price * item.quantity
        item_count += item.quantity
        compare_at = item.product.compare_at_price
        if compare_at and (item.variant is None or item.variant.price_override is None) and compare_at > item.unit_price:
            savings += (compare_at - item.unit_price) * item.quantity
    from .coupons import apply_to_cart
    payable = [item for item in lines if item.state['status'] not in NOT_PAYABLE]
    coupon_result, coupon_info = apply_to_cart(cart, payable, cart.user) if payable else (None, None)
    discount = coupon_result['items'] if coupon_result else Decimal('0')
    return {
        'lines': lines,
        'subtotal': subtotal,
        'savings': savings,
        'discount_total': discount,
        'coupon': coupon_info,
        'coupon_result': coupon_result,
        'total': subtotal - discount,
        'item_count': item_count,
        'line_count': len(lines),
        'warnings': warnings,
        'can_checkout': bool(lines) and not any(item.state['status'] in BLOCKING for item in lines),
    }


def _resolve(product_id, variant_id):
    product = None
    if str(product_id or '').isdigit():
        product = Product.objects.visible().filter(pk=product_id).first()
    if product is None:
        raise CartError('Product not found', code='not_found')
    variant = None
    if product.has_variants:
        if str(variant_id or '').isdigit():
            variant = ProductVariant.objects.filter(pk=variant_id, product=product, is_active=True).first()
        if variant is None:
            raise CartError('Please choose a size.', code='variant_required')
    elif variant_id:
        raise CartError('This product has no sizes.', code='invalid_variant')
    return product, variant


def add_item(user, product_id, variant_id=None, quantity=1):
    """Add to the cart, merging with an existing line for the same product and size."""
    from .library import owned_product_ids

    quantity = parse_quantity(quantity)
    product, variant = _resolve(product_id, variant_id)
    if product.is_digital and product.pk in owned_product_ids(user):
        raise CartError(OWNED_MESSAGE, code=OWNED)
    cart = get_cart(user)
    for attempt in range(2):
        try:
            with transaction.atomic():
                Cart.objects.select_for_update().filter(pk=cart.pk).first()
                item = CartItem.objects.filter(cart=cart, product=product, variant=variant).first()
                new_quantity = quantity + (item.quantity if item else 0)
                if product.is_digital:
                    # One copy of a download is all anyone needs.
                    new_quantity = quantity = 1
                if new_quantity > CartItem.MAX_QUANTITY:
                    raise CartError(f'You can order at most {CartItem.MAX_QUANTITY} of one item.',
                                    code='invalid_quantity', available=CartItem.MAX_QUANTITY)
                check_stock(product, variant, new_quantity, own_held(user, product, variant))
                price = product.price_for(variant)
                if item:
                    item.quantity = new_quantity
                    item.price_seen = price
                    item.save(update_fields=['quantity', 'price_seen', 'updated_at'])
                else:
                    item = CartItem.objects.create(cart=cart, product=product, variant=variant,
                                                   quantity=quantity, price_seen=price)
                Cart.objects.filter(pk=cart.pk).update(updated_at=item.updated_at)
                return cart, item
        except IntegrityError:
            # Another request created the same line at the same moment; retry once to merge into it.
            if attempt:
                raise


def top_up(user, product_id, variant_id, quantity):
    """
    Make sure the cart holds at least `quantity` of an item, without piling more on
    top of what is already there. Returns how many were added (0 if none needed).
    """
    cart = get_cart(user)
    existing = cart.items.filter(product_id=product_id, variant_id=variant_id).first()
    missing = quantity - (existing.quantity if existing else 0)
    if missing <= 0:
        return 0
    add_item(user, product_id, variant_id, missing)
    return missing


def set_quantity(item, quantity):
    quantity = parse_quantity(quantity)
    if item.product.is_digital and quantity > 1:
        raise CartError('A download only needs to be bought once.', code='invalid_quantity', available=1)
    # Only increases are checked: lowering an over-stock line is how customers fix it.
    if quantity > item.quantity:
        if line_state(item)['status'] == UNAVAILABLE:  # visibility doesn't depend on holds
            raise CartError('This item is no longer available.', code=UNAVAILABLE)
        check_stock(item.product, item.variant, quantity, own_held(item.cart.user, item.product, item.variant))
    item.quantity = quantity
    item.save(update_fields=['quantity', 'updated_at'])
    return item


def remove_item(item):
    item.delete()


def clear(cart):
    cart.items.all().delete()


def accept_prices(cart):
    """The customer has seen the current prices; stop flagging the change."""
    for item in cart.items.select_related('product', 'variant'):
        price = item.unit_price
        if item.price_seen != price:
            item.price_seen = price
            item.save(update_fields=['price_seen'])


def remove_ordered(user, order_items):
    """After an order is paid, take the bought quantities out of the cart (other lines stay)."""
    cart = getattr(user, 'cart', None)
    if cart is None:
        return
    for ordered in order_items:
        item = CartItem.objects.filter(cart=cart, product_id=ordered.product_id, variant_id=ordered.variant_id).first()
        if item is None:
            continue
        if item.quantity > ordered.quantity:
            item.quantity -= ordered.quantity
            item.save(update_fields=['quantity', 'updated_at'])
        else:
            item.delete()
