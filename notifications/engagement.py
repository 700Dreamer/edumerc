"""Emails that bring customers back: back in stock, booklists before term, reviews, the cart."""
from .format import absolute_media, first_name, fmt_date, frontend, money
from .mailer import Mailer


def product_url(product):
    return frontend(f'/edushop/product/{product.slug or product.pk}')


def _image(product):
    image = product.image or next((img.image for img in product.images.all()[:1]), None)
    try:
        return absolute_media(image.url) if image else ''
    except Exception:
        return ''


def back_in_stock(alert, variant=None):
    product, user = alert.product, alert.user
    price = variant.price if variant is not None else product.price
    size = variant.name if variant is not None else ''
    stock = (variant.stock if variant is not None else product.stock) if product.track_stock else None
    return Mailer.send('customer.back_in_stock', user.email, {
        'name': first_name(user, 'there'),
        'product': product.title,
        'size': size,
        'items': [{'image': _image(product), 'name': product.title,
                   'meta': f'Size {size}' if size and not size.lower().startswith('size') else size,
                   'total': money(price)}],
        'items_title': 'Back in stock',
        'stock': stock,
        'stock_lead': f'Only {stock} left.' if stock else '',
        'button': {'text': 'Buy it now', 'url': product_url(product)},
        'manage_reason': 'You asked us to tell you when this was back.',
        'manage_url': product_url(product), 'manage_text': 'View the product',
    }, user=user, about=product, dedupe_key=f'stock:{alert.pk}:{alert.created_at:%Y%m%d%H%M%S}')


def booklist_reminder(reminder, term, lists):
    user, school = reminder.user, reminder.school
    school_url = frontend(f'/school/{school.pk}?tab=booklists')
    return Mailer.send('customer.booklist_reminder', user.email, {
        'name': first_name(user, 'there'),
        'school': school.name,
        'term': term.name,
        'term_starts': fmt_date(term.starts_on),
        'lists_items': [{'name': bl.title, 'meta': bl.level.name if bl.level_id else '',
                         'note': ' · '.join(x for x in [bl.get_term_display() if bl.term else '', str(bl.year or '')]
                                            if x),
                         'link': school_url, 'action': 'Open the list', 'total': ''} for bl in lists[:8]],
        'steps': [{'title': 'Open the list for your child\'s class', 'state': 'now'},
                  {'title': 'Untick anything you already have, choose sizes', 'state': 'next'},
                  {'title': 'Add to cart and check out, with delivery to school if offered', 'state': 'next'}],
        'button': {'text': f"Open {school.name}'s booklists", 'url': school_url},
        'manage_reason': f'You asked for booklist reminders from {school.name}.',
        'manage_url': school_url, 'manage_text': 'Stop these reminders',
    }, user=user, about=school, dedupe_key=f'booklist:{reminder.pk}:{term.pk}')


def review_request(order, items):
    user = order.user
    first = items[0].product
    return Mailer.send('customer.review_request', user.email, {
        'name': first_name(user, 'there'),
        'code': order.code,
        'count': len(items),
        'first_product': first.title,
        'items': [{'image': _image(item.product), 'name': item.title or item.product.title,
                   'meta': item.variant_name, 'total': '',
                   'link': product_url(item.product) + '?review=1'} for item in items[:6]],
        'items_title': 'How did we do?',
        'button': {'text': 'Write a review' if len(items) == 1 else f'Review {first.title}',
                   'url': product_url(first) + '?review=1#reviews'},
    }, user=user, about=order, dedupe_key=f'review-ask:{order.pk}')


def cart_reminder(cart):
    from edushop.cart import NOT_PAYABLE, cart_lines, summarize
    user = cart.user
    lines = cart_lines(cart)
    summary = summarize(cart, lines)
    payable = [line for line in lines if line.state['status'] not in NOT_PAYABLE]
    if not payable:
        return None
    low = [line.product.title for line in payable
           if line.state.get('available') is not None and 0 < line.state['available'] <= 5][:2]
    return Mailer.send('customer.cart_reminder', user.email, {
        'name': first_name(user, 'there'),
        'count': summary['item_count'],
        'total': money(summary['total']),
        'items': [{'image': _image(line.product), 'name': line.product.title,
                   'meta': line.variant.name if line.variant else '', 'qty': line.quantity,
                   'unit': money(line.unit_price), 'total': money(line.unit_price * line.quantity)}
                  for line in payable[:6]],
        'more': max(len(payable) - 6, 0),
        'low_stock': low,
        'coupon': summary['coupon'] if summary['coupon'] and summary['coupon']['valid'] else None,
        'low_stock_text': (f'{" and ".join(low)} {"is" if len(low) == 1 else "are"} running low.' if low else ''),
        'button': {'text': 'Go to my cart', 'url': frontend('/edushop/cart')},
    }, user=user, about=cart, dedupe_key=f'cart:{cart.pk}:{cart.updated_at:%Y%m%d%H%M}')


def review_replied(review):
    user, product = review.user, review.product
    return Mailer.send('customer.review_replied', user.email, {
        'name': first_name(user, 'there'),
        'product': product.title,
        'rating': review.rating,
        'stars': '★' * review.rating + '☆' * (5 - review.rating),
        'review_title': review.title,
        'review_body': review.body,
        'reply': review.staff_reply,
        'button': {'text': 'See it on the product page', 'url': product_url(product) + '#reviews'},
    }, user=user, about=review, dedupe_key=f'review-reply:{review.pk}:{review.replied_at:%Y%m%d%H%M%S}')
