from django.db import migrations

PAID_STATES = ['PAID', 'PROCESSING', 'READY_FOR_PICKUP', 'OUT_FOR_DELIVERY', 'DELIVERED', 'COMPLETED']


def grant_owned_downloads(apps, schema_editor):
    """Customers who already paid for downloads get them in their library."""
    OrderItem = apps.get_model('edushop', 'OrderItem')
    LibraryItem = apps.get_model('edushop', 'LibraryItem')
    items = (OrderItem.objects.filter(kind='DIGITAL', order__status__in=PAID_STATES, product__isnull=False)
             .select_related('order').order_by('order__created_at', 'id'))
    for item in items:
        LibraryItem.objects.get_or_create(user_id=item.order.user_id, product_id=item.product_id,
                                          defaults={'order_item': item})


class Migration(migrations.Migration):
    dependencies = [('edushop', '0014_downloads_clubs_booklists')]
    operations = [migrations.RunPython(grant_owned_downloads, migrations.RunPython.noop)]
