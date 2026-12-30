from datetime import timedelta

from django.db import migrations

OLD_TO_NEW = {
    'Pending': 'PENDING_PAYMENT',
    'Unpaid': 'PENDING_PAYMENT',
    'Paid': 'PAID',
    'Processing': 'PROCESSING',
    'Delivered': 'DELIVERED',
    'Cancelled': 'CANCELLED',
}
NEW_TO_OLD = {
    'PENDING_PAYMENT': 'Pending',
    'PAID': 'Paid',
    'PROCESSING': 'Processing',
    'READY_FOR_PICKUP': 'Processing',
    'OUT_FOR_DELIVERY': 'Processing',
    'DELIVERED': 'Delivered',
    'COMPLETED': 'Delivered',
    'CANCELLED': 'Cancelled',
}


def new_code(Order, created):
    import secrets
    alphabet = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ'
    while True:
        code = f"ES-{created:%y%m}-{''.join(secrets.choice(alphabet) for _ in range(5))}"
        if not Order.objects.filter(code=code).exists():
            return code


def forwards(apps, schema_editor):
    Order = apps.get_model('edushop', 'Order')
    OrderStatusEvent = apps.get_model('edushop', 'OrderStatusEvent')
    for order in Order.objects.select_related('user', 'transaction').prefetch_related('items__product'):
        items = list(order.items.all())
        for item in items:
            item.title = item.product.title
            item.sku = item.product.sku or ''
            item.kind = item.product.kind
            item.save(update_fields=['title', 'sku', 'kind'])
        status = OLD_TO_NEW.get(order.status, order.status)
        order.status = status
        order.code = new_code(Order, order.created_at)
        order.subtotal = sum((i.price * i.quantity for i in items), 0) or order.total_price
        user = order.user
        order.contact_name = f'{user.first_name} {user.last_name}'.strip() or user.username
        order.contact_email = user.email or ''
        physical = any(i.kind != 'DIGITAL' for i in items)
        order.delivery_method = 'DELIVERY' if physical else 'NONE'
        if physical:
            order.delivery_place = 'Not recorded'
        if status == 'PENDING_PAYMENT':
            # Gives a payment still open at PesaPal the usual 24 hours before the order closes.
            order.hold_expires_at = order.created_at + timedelta(hours=24)
        if status in ('PAID', 'PROCESSING', 'DELIVERED'):
            txn = order.transaction
            order.paid_at = (txn.settled_at if txn and txn.settled_at else None) or order.created_at
        if status == 'DELIVERED':
            order.delivered_at = order.created_at
        if status == 'CANCELLED':
            order.cancelled_at = order.created_at
        order.save()
        OrderStatusEvent.objects.create(order=order, from_status='', to_status=status, actor_type='system',
                                        note='Order recorded before the order history was kept.')
        OrderStatusEvent.objects.filter(order=order).update(created_at=order.created_at)


def backwards(apps, schema_editor):
    Order = apps.get_model('edushop', 'Order')
    for order in Order.objects.all():
        order.status = NEW_TO_OLD.get(order.status, order.status)
        order.save(update_fields=['status'])


class Migration(migrations.Migration):

    dependencies = [
        ('edushop', '0010_orders_delivery'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
