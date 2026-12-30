from django.db import migrations, models


class Migration(migrations.Migration):
    # Kept apart from 0008 so the duplicate merge is committed before the unique indexes are built.

    dependencies = [
        ('edushop', '0008_cart_lines'),
    ]

    operations = [
        migrations.AddConstraint(
            model_name='cartitem',
            constraint=models.UniqueConstraint(condition=models.Q(('variant__isnull', True)), fields=('cart', 'product'), name='uniq_cart_product_no_variant'),
        ),
        migrations.AddConstraint(
            model_name='cartitem',
            constraint=models.UniqueConstraint(condition=models.Q(('variant__isnull', False)), fields=('cart', 'product', 'variant'), name='uniq_cart_product_variant'),
        ),
    ]
