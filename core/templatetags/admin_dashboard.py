"""The cards at the top of the admin home page: today's numbers and the work waiting."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django import template
from django.conf import settings
from django.db.models import Count, Q, Sum
from django.urls import reverse
from django.utils import timezone

register = template.Library()


def _money(value):
    return f'UGX {value or 0:,.0f}'


@register.inclusion_tag('admin/_dashboard.html', takes_context=True)
def admin_dashboard(context):
    request = context.get('request')
    if not request or not request.user.is_staff:
        return {'cards': []}
    from core.models import JobRun
    from edushop.admin import low_stock_rows
    from edushop.models import Order, Refund
    from notifications.digest import JOB_LATE_AFTER
    from notifications.models import AdminNotification, EmailLog

    zone = ZoneInfo(getattr(settings, 'DISPLAY_TIME_ZONE', 'Africa/Kampala'))
    now = timezone.now()
    start = datetime.combine(timezone.localtime(now, zone).date(), time.min, tzinfo=zone)
    today = Order.objects.filter(paid_at__gte=start).exclude(status=Order.CANCELLED) \
        .aggregate(n=Count('id'), total=Sum('total_price'))
    queue = Order.objects.aggregate(
        to_prepare=Count('id', filter=Q(status=Order.PAID)),
        in_progress=Count('id', filter=Q(status__in=[Order.PROCESSING, Order.READY_FOR_PICKUP,
                                                    Order.OUT_FOR_DELIVERY])),
        attention=Count('id', filter=Q(needs_attention=True) & ~Q(status=Order.CANCELLED)),
    )
    refunds = Refund.objects.filter(status__in=Refund.OPEN_STATES).count()
    low = len(low_stock_rows(settings.SHOP_LOW_STOCK_AT))
    failed_mail = EmailLog.objects.filter(status=EmailLog.STATUS_FAILED, created_at__gte=now - timedelta(days=1)).count()
    unread = AdminNotification.objects.filter(read_at__isnull=True).count()
    problems = [job.name for job in JobRun.objects.all()
                if not job.last_ok or (JOB_LATE_AFTER.get(job.name) and job.last_finished_at
                                       and now - job.last_finished_at > JOB_LATE_AFTER[job.name])]
    orders = reverse('admin:edushop_order_changelist')

    def card(label, value, sub, url, tone=''):
        return {'label': label, 'value': value, 'sub': sub, 'url': url, 'tone': tone}

    from edushop.models import ProductReview
    reviews = ProductReview.objects.filter(status=ProductReview.PENDING).count()
    cards = [
        card('Paid today', today['n'] or 0, _money(today['total']), f'{orders}?paid_at__gte={start:%Y-%m-%d}'),
        card('To prepare', queue['to_prepare'], 'paid, not started', f'{orders}?queue=to_prepare',
             'alert' if queue['to_prepare'] else ''),
        card('In progress', queue['in_progress'], 'preparing, ready or on the way', f'{orders}?status__in=PROCESSING,'
             'READY_FOR_PICKUP,OUT_FOR_DELIVERY'),
        card('Refund requests', refunds, 'waiting for a decision or payout',
             reverse('admin:edushop_refund_changelist') + '?status__in=REQUESTED,APPROVED', 'alert' if refunds else ''),
        card('Needs attention', queue['attention'], 'flagged orders', f'{orders}?queue=attention',
             'alert' if queue['attention'] else ''),
        card('Reviews to check', reviews, 'waiting to be published',
             reverse('admin:edushop_productreview_changelist') + '?status__exact=PENDING', 'warn' if reviews else ''),
        card('Low stock', low, f'at or below {settings.SHOP_LOW_STOCK_AT}', reverse('admin:edushop_product_restock'),
             'warn' if low else ''),
        card('Failed emails', failed_mail, 'last 24 hours',
             reverse('admin:notifications_emaillog_changelist') + '?status__exact=failed', 'alert' if failed_mail else ''),
        card('Background jobs', 'OK' if not problems else len(problems),
             'all running' if not problems else ', '.join(problems)[:80], reverse('admin:core_jobrun_changelist'),
             'alert' if problems else 'good'),
        card('Notifications', unread, 'unread', reverse('admin:notifications_adminnotification_changelist'),
             'warn' if unread else ''),
    ]
    return {'cards': cards, 'reports_url': reverse('admin:edushop_reports')}
