"""
Bringing customers back: reviews, back-in-stock alerts, booklist reminders before term,
review requests after delivery and a reminder about items left in the cart.
"""
import logging
from datetime import timedelta

from django.db import transaction as db_transaction
from django.db.models import Avg, Count, F, Q
from django.urls import reverse
from django.utils import timezone

from core.jobs import tracked

from .models import (
    Booklist, BooklistReminder, Cart, LibraryItem, Order, OrderItem, Product, ProductReview, ProductVariant, StockAlert,
    TermDate,
)

logger = logging.getLogger(__name__)

REVIEWABLE_STATES = (Order.DELIVERED, Order.COMPLETED)
# Ask for a review this long after delivery, and stop asking after the second figure.
REVIEW_ASK_AFTER = timedelta(days=3)
REVIEW_ASK_UNTIL = timedelta(days=14)
CART_REMIND_AFTER = timedelta(hours=24)
CART_REMIND_UNTIL = timedelta(days=4)
BOOKLIST_REMIND_DAYS = 14


class EngagementError(Exception):
    def __init__(self, message, code='invalid', status=400, field=None):
        super().__init__(message)
        self.message, self.code, self.status, self.field = message, code, status, field

    def as_response_data(self):
        data = {'error': self.message, 'code': self.code}
        if self.field:
            data['field'] = self.field
        return data


# ---------------------------------------------------------------------------
# Reviews
# ---------------------------------------------------------------------------
def purchase_for_review(user, product):
    """The order line that lets this customer review the product, or None."""
    if not user or not user.is_authenticated:
        return None
    items = OrderItem.objects.filter(order__user=user, product=product).select_related('order') \
        .order_by('-order__created_at')
    if product.kind == Product.KIND_DIGITAL:
        owned = LibraryItem.objects.filter(user=user, product=product, revoked_at__isnull=True).exists()
        return items.filter(order__status__in=Order.PAID_STATES).first() if owned else None
    return items.filter(order__status__in=REVIEWABLE_STATES).first()


def review_status(user, product):
    """(can_review, reason) for the product page."""
    if not user or not user.is_authenticated:
        return False, 'Sign in to review products you have bought.'
    if purchase_for_review(user, product) is None:
        if product.kind == Product.KIND_DIGITAL:
            return False, 'Only customers who bought this download can review it.'
        return False, 'You can review this once your order has been delivered.'
    return True, ''


def save_review(user, product, *, rating, title='', body=''):
    """Create or edit the customer's review. Every new version waits for approval."""
    purchase = purchase_for_review(user, product)
    if purchase is None:
        raise EngagementError(review_status(user, product)[1], code='not_verified', status=403)
    try:
        rating = int(rating)
    except (TypeError, ValueError):
        rating = 0
    if not 1 <= rating <= 5:
        raise EngagementError('Choose from 1 to 5 stars.', code='rating_required', field='rating')
    title, body = (title or '').strip()[:120], (body or '').strip()
    if len(body) > 2000:
        raise EngagementError('Please keep your review under 2,000 characters.', code='too_long', field='body')
    with db_transaction.atomic():
        review, created = ProductReview.objects.select_for_update().get_or_create(
            product=product, user=user,
            defaults={'rating': rating, 'title': title, 'body': body, 'order_item': purchase})
        if not created:
            was_published = review.status == ProductReview.APPROVED
            review.rating, review.title, review.body = rating, title, body
            review.order_item = purchase
            review.status = ProductReview.PENDING
            review.save()
            if was_published:
                refresh_rating(product)
    from notifications.models import AdminNotification
    try:
        AdminNotification.objects.create(
            kind='shop.review_submitted', title=f'{"New" if created else "Edited"} {rating}★ review: {product.title}'[:255],
            body=(title or body)[:300], link=reverse('admin:edushop_productreview_change', args=[review.pk]))
    except Exception:
        logger.exception('Could not add the review notification')
    return review


def refresh_rating(product):
    stats = product.reviews.filter(status=ProductReview.APPROVED).aggregate(avg=Avg('rating'), n=Count('id'))
    Product.objects.filter(pk=product.pk).update(rating_avg=round(stats['avg'] or 0, 2), rating_count=stats['n'])


def rating_summary(product):
    approved = product.reviews.filter(status=ProductReview.APPROVED)
    counts = dict(approved.values_list('rating').annotate(n=Count('id')))
    return {'average': float(product.rating_avg), 'count': product.rating_count,
            'distribution': {str(star): counts.get(star, 0) for star in range(5, 0, -1)}}


def moderate(review, status, staff=None, note=''):
    review.status = status
    if note:
        review.moderation_note = note[:255]
    review.save(update_fields=['status', 'moderation_note', 'updated_at'])
    refresh_rating(review.product)


def reply(review, text):
    """Staff answer a review; the customer is told when it is published."""
    review.staff_reply = text.strip()
    review.replied_at = timezone.now() if review.staff_reply else None
    review.save(update_fields=['staff_reply', 'replied_at', 'updated_at'])
    if review.staff_reply and review.status == ProductReview.APPROVED:
        from notifications.engagement import review_replied
        review_replied(review)


# ---------------------------------------------------------------------------
# Back in stock
# ---------------------------------------------------------------------------
def in_stock(product, variant=None):
    if not product.track_stock:
        return True
    if variant is not None:
        return variant.is_active and variant.stock > 0
    if product.variants.filter(is_active=True).exists():
        return False  # a size has to be chosen
    return product.stock > 0


def request_stock_alert(user, product, variant=None):
    if variant is None and product.variants.filter(is_active=True).exists():
        raise EngagementError('Choose a size first.', code='size_required', field='variant_id')
    if in_stock(product, variant):
        raise EngagementError('Good news: this is in stock now.', code='in_stock')
    alert, _ = StockAlert.objects.update_or_create(user=user, product=product, variant=variant,
                                                   defaults={'notified_at': None})
    return alert


def cancel_stock_alert(user, product, variant=None):
    StockAlert.objects.filter(user=user, product=product, variant=variant, notified_at__isnull=True).delete()


def my_alerts(user, product):
    """Sizes (or None for the product) this customer is waiting for."""
    if not user or not user.is_authenticated:
        return []
    return list(StockAlert.objects.filter(user=user, product=product, notified_at__isnull=True)
                .values_list('variant_id', flat=True))


def restocked(product_id, variant_id=None):
    """Stock went from none to some: email everyone waiting (once each)."""
    product = Product.objects.filter(pk=product_id, is_active=True).first()
    if product is None:
        return 0
    variant = ProductVariant.objects.filter(pk=variant_id).first() if variant_id else None
    alerts = StockAlert.objects.filter(product=product, notified_at__isnull=True).select_related('user', 'variant')
    alerts = alerts.filter(Q(variant=variant) | Q(variant__isnull=True)) if variant else alerts.filter(variant__isnull=True)
    from notifications.engagement import back_in_stock
    sent = 0
    for alert in alerts[:500]:
        back_in_stock(alert, variant or alert.variant)
        alert.notified_at = timezone.now()
        alert.save(update_fields=['notified_at'])
        sent += 1
    return sent


def watch_stock(sender, instance, **kwargs):
    """pre_save: remember the old stock so post_save can tell a restock from any other change."""
    if instance.pk:
        instance._old_stock = sender.objects.filter(pk=instance.pk).values_list('stock', flat=True).first()


def stock_saved(sender, instance, created, **kwargs):
    old = getattr(instance, '_old_stock', None)
    if created or old is None or old > 0 or instance.stock <= 0:
        return
    if sender is ProductVariant:
        product_id, variant_id = instance.product_id, instance.pk
    else:
        product_id, variant_id = instance.pk, None
    db_transaction.on_commit(lambda: restocked(product_id, variant_id))


def restocked_by_update(product_ids=(), variant_ids=()):
    """For bulk stock changes that skip save() (e.g. queryset.update)."""
    for pk in product_ids:
        db_transaction.on_commit(lambda pk=pk: restocked(pk))
    for variant in ProductVariant.objects.filter(pk__in=variant_ids):
        db_transaction.on_commit(lambda v=variant: restocked(v.product_id, v.pk))


# ---------------------------------------------------------------------------
# Booklist reminders
# ---------------------------------------------------------------------------
def set_booklist_reminder(user, school, on=True):
    if on:
        BooklistReminder.objects.get_or_create(user=user, school=school)
    else:
        BooklistReminder.objects.filter(user=user, school=school).delete()
    return on


def next_term(today=None):
    today = today or timezone.localdate()
    return TermDate.objects.filter(is_active=True, starts_on__gte=today).order_by('starts_on').first()


@tracked('shop_booklist_reminders')
def send_booklist_reminders(today=None):
    """Daily: two weeks before term, remind parents who asked, once per term."""
    today = today or timezone.localdate()
    term = next_term(today)
    if term is None or (term.starts_on - today).days > BOOKLIST_REMIND_DAYS:
        return {'sent': 0}
    from notifications.engagement import booklist_reminder
    sent = 0
    due = BooklistReminder.objects.filter(Q(last_term__isnull=True) | ~Q(last_term=term)) \
        .select_related('user', 'school')
    for reminder in due[:2000]:
        lists = list(Booklist.objects.filter(school=reminder.school, is_active=True).select_related('level'))
        if lists:
            booklist_reminder(reminder, term, lists)
            sent += 1
        reminder.last_term = term
        reminder.save(update_fields=['last_term'])
    return {'sent': sent, 'term': term.name}


# ---------------------------------------------------------------------------
# Review requests and cart reminders (marketing: only with consent)
# ---------------------------------------------------------------------------
@tracked('shop_review_requests')
def send_review_requests(now=None):
    """Daily: a few days after delivery, ask once for reviews of what was bought."""
    now = now or timezone.now()
    from notifications.engagement import review_request
    orders = Order.objects.filter(status__in=REVIEWABLE_STATES, delivered_at__lte=now - REVIEW_ASK_AFTER,
                                  delivered_at__gte=now - REVIEW_ASK_UNTIL,
                                  user__profile__marketing_opt_in=True) \
        .select_related('user').prefetch_related('items__product')
    sent = 0
    for order in orders[:500]:
        reviewed = set(ProductReview.objects.filter(user=order.user).values_list('product_id', flat=True))
        items = [item for item in order.items.all() if item.product_id not in reviewed
                 and item.fulfilment_status != 'REFUNDED']
        if items:
            log = review_request(order, items)
            sent += int(bool(log) and log.status != 'skipped')
    return {'sent': sent}


@tracked('shop_cart_reminders')
def send_cart_reminders(now=None):
    """Hourly: one reminder about items left in the cart for a day, unless they ordered since."""
    now = now or timezone.now()
    from notifications.engagement import cart_reminder
    carts = Cart.objects.filter(updated_at__lte=now - CART_REMIND_AFTER, updated_at__gte=now - CART_REMIND_UNTIL,
                                items__isnull=False, user__profile__marketing_opt_in=True) \
        .filter(Q(reminded_at__isnull=True) | Q(reminded_at__lt=F('updated_at'))) \
        .select_related('user').distinct()
    sent = 0
    for cart in carts[:500]:
        if Order.objects.filter(user=cart.user, created_at__gte=cart.updated_at).exists():
            continue
        log = cart_reminder(cart)
        # update() keeps updated_at as it was, so the cart doesn't look freshly changed.
        Cart.objects.filter(pk=cart.pk).update(reminded_at=now)
        sent += int(bool(log) and log.status != 'skipped')
    return {'sent': sent}

