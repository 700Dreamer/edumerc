"""The staff morning summary: yesterday's numbers, today's to-do list, stock and system health."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import Count, Q, Sum
from django.urls import reverse
from django.utils import timezone

from core.jobs import tracked

from .format import admin_url, fmt_day, money
from .mailer import Mailer
from .models import EmailLog

# A job that hasn't finished within this long is reported as late.
JOB_LATE_AFTER = {
    'payments_verify_pending': timedelta(minutes=30),
    'shop_expire_unpaid_orders': timedelta(minutes=30),
    'shop_chase_unpaid_orders': timedelta(minutes=45),
    'clubs_membership_reminders': timedelta(hours=3),
    'mail_retry_failed': timedelta(hours=2),
}


def day_window(local_date):
    zone = ZoneInfo(getattr(settings, 'DISPLAY_TIME_ZONE', 'Africa/Kampala'))
    start = datetime.combine(local_date, time.min, tzinfo=zone)
    return start, start + timedelta(days=1)


def plural(n, word, many=None):
    return f'{n} {word if n == 1 else (many or word + "s")}'


def low_stock_items(limit):
    from edushop.models import Product, ProductVariant
    items = []
    plain = Product.objects.filter(is_active=True, track_stock=True, stock__lte=limit) \
        .annotate(sizes=Count('variants', filter=Q(variants__is_active=True))).filter(sizes=0)
    for product in plain.order_by('stock', 'title')[:10]:
        items.append({'name': product.title, 'left': product.stock})
    for variant in ProductVariant.objects.filter(is_active=True, product__is_active=True, product__track_stock=True,
                                                 stock__lte=limit).select_related('product') \
            .order_by('stock')[:10]:
        items.append({'name': f'{variant.product.title} ({variant.name})', 'left': variant.stock})
    items.sort(key=lambda i: i['left'])
    return [{'name': i['name'], 'meta': 'Sold out' if i['left'] <= 0 else f'{i["left"]} left', 'highlight': True,
             'total': ''} for i in items[:8]]


def build_context(now=None):
    from core.models import JobRun
    from edushop.models import Order
    from eduquest.models import MaterialOrder
    from payments.models import Transaction

    now = now or timezone.now()
    today = timezone.localtime(now, ZoneInfo(getattr(settings, 'DISPLAY_TIME_ZONE', 'Africa/Kampala'))).date()
    start, end = day_window(today - timedelta(days=1))

    paid_orders = Order.objects.filter(paid_at__gte=start, paid_at__lt=end)
    order_stats = paid_orders.aggregate(n=Count('id'), total=Sum('total_price'))
    money_in = Transaction.objects.filter(status='COMPLETED', settled_at__gte=start, settled_at__lt=end) \
        .exclude(payment_method='WALLET').aggregate(n=Count('id'), total=Sum('amount'))
    new_people = get_user_model().objects.filter(date_joined__gte=start, date_joined__lt=end).count()

    counts = Order.objects.aggregate(
        to_prepare=Count('id', filter=Q(status=Order.PAID)),
        preparing=Count('id', filter=Q(status=Order.PROCESSING)),
        ready=Count('id', filter=Q(status=Order.READY_FOR_PICKUP)),
        out=Count('id', filter=Q(status=Order.OUT_FOR_DELIVERY)),
        attention=Count('id', filter=Q(needs_attention=True) & ~Q(status=Order.CANCELLED)),
        unpaid=Count('id', filter=Q(status=Order.PENDING_PAYMENT)),
    )
    quest_pending = MaterialOrder.objects.filter(status='PENDING').count()

    n_orders = order_stats['n'] or 0
    if n_orders:
        headline = (f'Yesterday brought in {plural(n_orders, "shop order")} worth '
                    f'{money(order_stats["total"] or 0)}.')
    else:
        headline = 'Yesterday was quiet: no new shop orders.'
    if counts['to_prepare']:
        headline += f' {plural(counts["to_prepare"], "order")} {"is" if counts["to_prepare"] == 1 else "are"} ' \
                    'waiting to be prepared.'

    def todo(label, n, alert=False):
        return {'label': label, 'value': str(n), 'tone': 'alert' if alert and n else None, 'strong': bool(n)}

    todo_rows = [
        todo('Paid, waiting to be prepared', counts['to_prepare'], alert=True),
        todo('Being prepared', counts['preparing']),
        todo('Ready for collection', counts['ready']),
        todo('Out for delivery', counts['out']),
        todo('Flagged: needs attention', counts['attention'], alert=True),
        todo('Awaiting payment (items reserved)', counts['unpaid']),
        todo('EduQuest requests to approve', quest_pending, alert=True),
    ]

    failed_mail = EmailLog.objects.filter(status=EmailLog.STATUS_FAILED, created_at__gte=now - timedelta(days=1)).count()
    stuck_payments = Transaction.objects.filter(status='PENDING', created_at__lte=now - timedelta(hours=1),
                                                created_at__gte=now - timedelta(days=2)).count()
    problems = []
    for job in JobRun.objects.all():
        late_after = JOB_LATE_AFTER.get(job.name)
        if not job.last_ok:
            problems.append(f'{job.name} failed')
        elif late_after and job.last_finished_at and now - job.last_finished_at > late_after:
            problems.append(f'{job.name} late')
    health_rows = [
        {'label': 'Emails that failed to send (24 h)', 'value': str(failed_mail),
         'tone': 'alert' if failed_mail else 'good'},
        {'label': 'Payments still pending after an hour', 'value': str(stuck_payments),
         'tone': 'alert' if stuck_payments else 'good'},
        {'label': 'Background jobs', 'value': 'All running' if not problems else ', '.join(problems),
         'tone': 'alert' if problems else 'good'},
    ]

    return {
        'today': fmt_day(now),
        'headline': headline,
        'tiles': [
            {'label': 'Shop orders', 'value': str(n_orders), 'sub': money(order_stats['total'] or 0)},
            {'label': 'Money received', 'value': money(money_in['total'] or 0),
             'sub': plural(money_in['n'] or 0, 'payment')},
            {'label': 'New accounts', 'value': str(new_people), 'sub': 'yesterday'},
        ],
        'todo_rows': todo_rows,
        'low_stock': low_stock_items(settings.SHOP_LOW_STOCK_AT),
        'health_rows': health_rows,
        'admin_button': {'text': 'Open the admin', 'url': admin_url('admin:index')},
    }


@tracked('admin_morning_digest')
def send_morning_digest():
    context = build_context()
    Mailer.send_admin(
        'admin.morning_digest', context,
        title=f'Morning summary · {context["today"]}', body=context['headline'],
        link=reverse('admin:index'), dedupe_key=f'morning_digest:{timezone.localdate()}',
    )
    return {'sent': True}
