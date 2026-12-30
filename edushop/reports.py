"""Shop sales reports for the admin: one date range, several views of it, each exportable as CSV."""
import csv
import io
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db.models import Count, DecimalField, ExpressionWrapper, F, Q, Sum
from django.db.models.functions import Coalesce, TruncDate, TruncMonth
from django.utils import timezone

from .models import ClubProduct, Order, OrderItem, Refund

ZERO = Decimal('0')
MONEY = DecimalField(max_digits=14, decimal_places=2)
# Orders that count as sales: paid at some point and not reopened as unpaid.
SOLD_STATES = Order.PAID_STATES + (Order.REFUNDED,)

PRESETS = [
    ('7d', 'Last 7 days'),
    ('30d', 'Last 30 days'),
    ('month', 'This month'),
    ('last_month', 'Last month'),
    ('year', 'This year'),
]


def local_zone():
    return ZoneInfo(getattr(settings, 'DISPLAY_TIME_ZONE', 'Africa/Kampala'))


def resolve_range(preset=None, start=None, end=None, today=None):
    """Returns (first day, last day, label). Dates are inclusive and in Uganda time."""
    today = today or timezone.localtime(timezone.now(), local_zone()).date()
    if start and end:
        try:
            first, last = date.fromisoformat(start), date.fromisoformat(end)
            if first <= last:
                return first, last, f'{first:%d %b %Y} – {last:%d %b %Y}'
        except ValueError:
            pass
    preset = preset or '30d'
    if preset == '7d':
        first, last = today - timedelta(days=6), today
    elif preset == 'month':
        first, last = today.replace(day=1), today
    elif preset == 'last_month':
        last = today.replace(day=1) - timedelta(days=1)
        first = last.replace(day=1)
    elif preset == 'year':
        first, last = today.replace(month=1, day=1), today
    else:
        preset, first, last = '30d', today - timedelta(days=29), today
    return first, last, dict(PRESETS)[preset]


def bounds(first, last):
    zone = local_zone()
    return (datetime.combine(first, time.min, tzinfo=zone),
            datetime.combine(last + timedelta(days=1), time.min, tzinfo=zone))


def line_value():
    return ExpressionWrapper(F('price') * F('quantity'), output_field=MONEY)


def build(first, last):
    start, end = bounds(first, last)
    orders = Order.objects.filter(status__in=SOLD_STATES, paid_at__gte=start, paid_at__lt=end)
    items = OrderItem.objects.filter(order__in=orders)
    refunds = Refund.objects.filter(status=Refund.COMPLETED, completed_at__gte=start, completed_at__lt=end)

    totals = orders.aggregate(n=Count('id'), gross=Coalesce(Sum('total_price'), ZERO, output_field=MONEY),
                              delivery=Coalesce(Sum('delivery_fee'), ZERO, output_field=MONEY),
                              wallet=Coalesce(Sum('wallet_applied'), ZERO, output_field=MONEY))
    units = items.aggregate(n=Coalesce(Sum('quantity'), 0))['n']
    refunded = refunds.aggregate(total=Coalesce(Sum('amount'), ZERO, output_field=MONEY), n=Count('id'))
    n = totals['n']

    # Sales over time, including periods with nothing sold: by day up to a month, by month beyond.
    monthly = (last - first).days > 31
    trunc = TruncMonth if monthly else TruncDate
    by_period = {row['period']: row for row in orders.annotate(period=trunc('paid_at', tzinfo=local_zone()))
                 .values('period').annotate(orders=Count('id'), revenue=Sum('total_price'))}
    by_period = {(k.date() if hasattr(k, 'date') and monthly else k): v for k, v in by_period.items()}
    days = []
    peak = max([row['revenue'] for row in by_period.values()] or [ZERO]) or Decimal('1')
    period = first.replace(day=1) if monthly else first
    while period <= last:
        row = by_period.get(period, {'orders': 0, 'revenue': ZERO})
        days.append({'day': period, 'orders': row['orders'], 'revenue': row['revenue'],
                     'width': int(row['revenue'] / peak * 100) if row['revenue'] else 0})
        period = (period.replace(day=28) + timedelta(days=4)).replace(day=1) if monthly else period + timedelta(days=1)

    products = list(items.values('product_id', 'title').annotate(
        units=Sum('quantity'), revenue=Sum(line_value()), refunded=Sum('refunded_quantity'))
        .order_by('-revenue')[:15])
    categories = list(items.values(name=Coalesce('product__category__name', F('kind'))).annotate(
        units=Sum('quantity'), revenue=Sum(line_value())).order_by('-revenue'))
    delivery = list(orders.values('delivery_method').annotate(orders=Count('id'), revenue=Sum('total_price'),
                                                             fees=Sum('delivery_fee')).order_by('-orders'))
    labels = dict(Order.DELIVERY_METHODS)
    for row in delivery:
        row['name'] = labels.get(row['delivery_method'], row['delivery_method'])
    places = list(orders.exclude(delivery_place='').values('delivery_method', 'delivery_place')
                  .annotate(orders=Count('id'), revenue=Sum('total_price')).order_by('-orders')[:15])
    schools = list(orders.filter(school__isnull=False).values(name=F('school__name'))
                   .annotate(orders=Count('id'), revenue=Sum('total_price')).order_by('-revenue')[:15])

    # Club-linked products: a product linked to several clubs counts for each.
    club_links = ClubProduct.objects.filter(product_id__in=items.values('product_id')).values('club_id', 'club__name',
                                                                                              'product_id')
    per_product = {row['product_id']: row for row in items.values('product_id').annotate(
        units=Sum('quantity'), revenue=Sum(line_value()))}
    clubs = {}
    for link in club_links:
        sold = per_product.get(link['product_id'])
        if not sold:
            continue
        club = clubs.setdefault(link['club_id'], {'name': link['club__name'], 'units': 0, 'revenue': ZERO,
                                                  'products': set()})
        if link['product_id'] not in club['products']:
            club['products'].add(link['product_id'])
            club['units'] += sold['units']
            club['revenue'] += sold['revenue']
    club_rows = sorted(({**c, 'products': len(c['products'])} for c in clubs.values()),
                       key=lambda c: c['revenue'], reverse=True)

    from payments.models import Transaction
    memberships = Transaction.objects.filter(transaction_type='CLUB', status='COMPLETED',
                                             settled_at__gte=start, settled_at__lt=end) \
        .aggregate(n=Count('id'), revenue=Coalesce(Sum('amount'), ZERO, output_field=MONEY))
    # Wallet money is counted once, from the orders' wallet part (whole or partial).
    paid_by = list(Transaction.objects.filter(transaction_type='SHOP', status='COMPLETED', settled_at__gte=start,
                                              settled_at__lt=end).exclude(payment_method='WALLET')
                   .values(method=Coalesce('payment_method', F('transaction_type')))
                   .annotate(payments=Count('id'), revenue=Sum('amount')).order_by('-revenue'))
    if totals['wallet']:
        paid_by.append({'method': 'EduMerc wallet', 'payments': orders.filter(wallet_applied__gt=0).count(),
                        'revenue': totals['wallet']})
    refund_rows = list(refunds.values('method').annotate(n=Count('id'), total=Sum('amount')).order_by('-total'))
    methods = dict(Refund.METHOD_CHOICES)
    for row in refund_rows:
        row['name'] = methods.get(row['method'], row['method'])

    coupon_rows = list(orders.exclude(coupon_code='').values('coupon_code').annotate(
        orders=Count('id'), discount=Sum('discount_total'), revenue=Sum('total_price')).order_by('-orders'))
    discounts = sum((row['discount'] for row in coupon_rows), ZERO)

    started = Order.objects.filter(created_at__gte=start, created_at__lt=end).count()
    return {
        'first': first, 'last': last, 'monthly': monthly,
        'kpis': [
            {'label': 'Orders', 'value': f'{n:,}', 'sub': f'{units:,} item{"s" if units != 1 else ""} sold'},
            {'label': 'Sales', 'value': money(totals['gross']), 'sub': f'incl. {money(totals["delivery"])} delivery'
                                                                       + (f', after {money(discounts)} in coupons'
                                                                          if discounts else '')},
            {'label': 'Refunds', 'value': money(refunded['total']), 'sub': f'{refunded["n"]} refund'
                                                                           f'{"s" if refunded["n"] != 1 else ""}'},
            {'label': 'Net sales', 'value': money(totals['gross'] - refunded['total']), 'sub': 'sales less refunds'},
            {'label': 'Average order', 'value': money(totals['gross'] / n if n else ZERO), 'sub': ''},
            {'label': 'Checkouts paid', 'value': f'{round(n / started * 100) if started else 0}%',
             'sub': f'{n:,} of {started:,} orders started'},
            {'label': 'Club memberships', 'value': f'{memberships["n"]:,}', 'sub': money(memberships['revenue'])},
        ],
        'days': days, 'products': products, 'categories': categories, 'delivery': delivery, 'places': places,
        'schools': schools, 'clubs': club_rows, 'paid_by': paid_by, 'refunds': refund_rows,
        'coupons': coupon_rows, 'discounts': discounts,
    }


def money(value):
    return f'UGX {Decimal(value or 0):,.0f}'


# Each exportable table: (title, columns as (heading, key)).
EXPORTS = {
    'days': ('Sales by day', [('Date', 'day'), ('Orders', 'orders'), ('Sales (UGX)', 'revenue')]),
    'products': ('Top products', [('Product', 'title'), ('Units', 'units'), ('Sales (UGX)', 'revenue'),
                                  ('Units refunded', 'refunded')]),
    'categories': ('Sales by category', [('Category', 'name'), ('Units', 'units'), ('Sales (UGX)', 'revenue')]),
    'delivery': ('Sales by delivery method', [('Method', 'name'), ('Orders', 'orders'), ('Sales (UGX)', 'revenue'),
                                              ('Delivery fees (UGX)', 'fees')]),
    'places': ('Sales by area', [('Method', 'delivery_method'), ('Area / point / school', 'delivery_place'),
                                 ('Orders', 'orders'), ('Sales (UGX)', 'revenue')]),
    'schools': ('School deliveries', [('School', 'name'), ('Orders', 'orders'), ('Sales (UGX)', 'revenue')]),
    'clubs': ('Club-linked products', [('Club', 'name'), ('Products', 'products'), ('Units', 'units'),
                                       ('Sales (UGX)', 'revenue')]),
    'paid_by': ('Payment methods', [('Method', 'method'), ('Payments', 'payments'), ('Amount (UGX)', 'revenue')]),
    'coupons': ('Coupons', [('Code', 'coupon_code'), ('Orders', 'orders'), ('Discount given (UGX)', 'discount'),
                            ('Sales (UGX)', 'revenue')]),
    'refunds': ('Refunds', [('Method', 'name'), ('Refunds', 'n'), ('Amount (UGX)', 'total')]),
}


def to_csv(report, key):
    title, columns = EXPORTS[key]
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([h for h, _ in columns])
    for row in report[key]:
        values = []
        for _, field in columns:
            value = row.get(field, '')
            if isinstance(value, Decimal):
                value = f'{value:.0f}'
            values.append(value)
        writer.writerow(values)
    return title, out.getvalue()
