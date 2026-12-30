"""Shop products linked to clubs and to school booklists."""
import re

from django.db.models import Q

from . import cart as cart_rules
from .models import Booklist, ClubProduct, LessonProduct, Product


def level_code(name):
    """Club level names look like "P.5"; shop level codes like "P5"."""
    return re.sub(r'[^A-Z0-9]', '', (name or '').upper())


def club_matches(club, exclude=(), limit=8):
    """Products for the club's class and subject. Clubs without a subject get no automatic matches."""
    if not club.subject_id:
        return []
    return list(
        Product.objects.visible()
        .filter(levels__code=level_code(club.level.name), subjects__name__iexact=club.subject.name)
        .exclude(pk__in=exclude).select_related('category').prefetch_related('levels', 'subjects', 'variants')
        .distinct().order_by('-is_featured', '-created_at')[:limit]
    )


def club_products(club):
    pins = list(ClubProduct.objects.filter(club=club, product__in=Product.objects.visible())
                .select_related('product__category').prefetch_related('product__levels', 'product__subjects',
                                                                      'product__variants'))
    pinned_ids = [pin.product_id for pin in pins]
    return {
        'kits': [pin for pin in pins if pin.role == ClubProduct.KIT],
        'recommended': [pin for pin in pins if pin.role == ClubProduct.RECOMMENDED],
        'related': club_matches(club, exclude=pinned_ids),
    }


def lesson_products(**where):
    """Products linked to lessons that can still be bought, e.g. lesson_products(lesson=lesson)."""
    return list(LessonProduct.objects.filter(product__in=Product.objects.visible(), **where)
                .select_related('product__category').prefetch_related('product__levels', 'product__subjects', 'product__variants'))


def club_product_ids(club):
    found = club_products(club)
    return [pin.product_id for pin in found['kits'] + found['recommended']] + [p.pk for p in found['related']]


def item_state(item):
    """What a parent needs to know about one booklist line before adding it."""
    product, variant = item.product, item.variant
    visible = product.is_active and product.category.is_active and (variant is None or variant.is_active)
    if not visible:
        return {'status': 'unavailable', 'message': 'No longer sold in the shop.'}
    if variant is None and product.has_variants:
        return {'status': 'choose', 'message': 'Choose a size or option.'}
    available = product.stock_for(variant)
    if available is not None and available <= 0:
        return {'status': 'out_of_stock', 'message': 'Out of stock for now.'}
    if available is not None and available < item.quantity:
        return {'status': 'short', 'message': f'Only {available} left.'}
    return {'status': 'ok', 'message': ''}


def add_booklist_to_cart(user, booklist, selections=None):
    """
    Put booklist items in the cart (topping up, never doubling). `selections` is a
    list of {item, quantity?, variant?}; without it every item that can be added is.
    Returns (added, skipped) lists of {item, title, ...}.
    """
    items = {item.pk: item for item in booklist.items.select_related('product__category', 'variant')}
    if selections is None:
        wanted = [{'item': pk} for pk in items]
    else:
        wanted = selections
    added, skipped = [], []
    for choice in wanted:
        item = items.get(_int(choice.get('item')))
        if item is None:
            continue
        variant_id = _int(choice.get('variant')) or item.variant_id
        quantity = _int(choice.get('quantity')) or item.quantity
        title = item.product.title
        if variant_id is None and item.product.has_variants:
            skipped.append({'item': item.pk, 'title': title, 'reason': 'Choose a size or option first.'})
            continue
        if variant_id and not item.product.variants.filter(pk=variant_id).exists():
            skipped.append({'item': item.pk, 'title': title, 'reason': 'That option is not available.'})
            continue
        try:
            count = cart_rules.top_up(user, item.product_id, variant_id, quantity)
        except cart_rules.CartError as error:
            skipped.append({'item': item.pk, 'title': title, 'reason': error.message})
            continue
        added.append({'item': item.pk, 'title': title, 'added': count})
    return added, skipped


def booklists_for_school(school):
    return Booklist.objects.filter(school=school, is_active=True).select_related('level', 'school')


def school_product_filter(school):
    return Q(booklist_items__booklist__school=school, booklist_items__booklist__is_active=True)


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
