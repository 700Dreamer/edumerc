"""Scheduled shop jobs (see core/management/commands/ensure_schedules.py)."""
import logging
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from core.jobs import tracked
from notifications import shop as shop_mail
from notifications.format import display_name, fmt_date, money

from .models import Order

logger = logging.getLogger(__name__)

# How long an order may sit in a step before staff are reminded.
STUCK_AFTER = {
    Order.PAID: timedelta(hours=48),
    Order.PROCESSING: timedelta(days=3),
    Order.READY_FOR_PICKUP: timedelta(days=7),
    Order.OUT_FOR_DELIVERY: timedelta(days=3),
}
STUCK_TITLES = {
    Order.PAID: 'Paid, not started (over 2 days)',
    Order.PROCESSING: 'Being prepared for over 3 days',
    Order.READY_FOR_PICKUP: 'Waiting for collection for over a week',
    Order.OUT_FOR_DELIVERY: 'Out for delivery for over 3 days',
}


@tracked('shop_chase_unpaid_orders')
def chase_unpaid_orders(limit=200):
    """Remind customers once about an order they started but haven't paid for, while it is still held."""
    now = timezone.now()
    started_before = now - timedelta(minutes=settings.SHOP_CHASE_UNPAID_AFTER_MINUTES)
    due = Order.objects.filter(
        status=Order.PENDING_PAYMENT, created_at__lte=started_before,
        hold_expires_at__gt=now + timedelta(minutes=10),
    ).select_related('user').order_by('created_at')[:limit]
    sent = 0
    for order in due:
        log = shop_mail.payment_not_completed(order, reason='reminder')
        sent += int(bool(log) and log.status != 'skipped')
    return {'checked': len(due), 'sent': sent}


def last_change(order):
    event = order.events.filter(to_status=order.status).order_by('-created_at').first()
    return event.created_at if event else order.updated_at


@tracked('shop_report_stuck_orders')
def report_stuck_orders():
    """Daily: tell staff about orders that have waited too long in one step."""
    now = timezone.now()
    groups = []
    total = 0
    for status, limit in STUCK_AFTER.items():
        rows = []
        for order in Order.objects.filter(status=status).select_related('user').order_by('updated_at'):
            since = last_change(order)
            if now - since < limit:
                continue
            days = (now - since).days
            rows.append({
                'label': f'{order.code} · {display_name(order.user)}',
                'value': f'{days} day{"s" if days != 1 else ""}',
                'sub': f'{order.get_delivery_method_display()} · {money(order.total_price)} · since {fmt_date(since)}',
                'tone': 'alert',
            })
        if rows:
            total += len(rows)
            groups.append({'title': STUCK_TITLES[status], 'rows': rows})
    attention = list(Order.objects.filter(needs_attention=True).exclude(status=Order.CANCELLED)
                     .select_related('user')[:20])
    if attention:
        total += len(attention)
        groups.append({'title': 'Flagged: needs attention', 'rows': [
            {'label': f'{o.code} · {display_name(o.user)}', 'value': o.get_status_display(),
             'sub': (o.staff_note or '').splitlines()[-1][:120] if o.staff_note else ''} for o in attention
        ]})
    if not total:
        return {'stuck': 0}
    from django.urls import reverse
    from notifications.format import admin_url
    from notifications.mailer import Mailer
    Mailer.send_admin(
        'admin.orders_stuck',
        {'groups': groups, 'total': total,
         'admin_button': {'text': 'Open orders', 'url': admin_url('admin:edushop_order_changelist')}},
        title=f'{total} order(s) waiting too long',
        body='; '.join(f'{g["title"]}: {len(g["rows"])}' for g in groups),
        link=reverse('admin:edushop_order_changelist'),
        dedupe_key=f'orders_stuck:{timezone.localdate()}',
    )
    return {'stuck': total}
