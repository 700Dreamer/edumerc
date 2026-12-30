from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('edushop', '0006_catalogue_data'),
    ]

    operations = [
        migrations.RemoveField(model_name='product', name='discount_price'),
        migrations.RemoveField(model_name='product', name='is_digital'),
        migrations.RemoveField(model_name='product', name='level'),
        migrations.AlterField(
            model_name='product',
            name='slug',
            field=models.SlugField(blank=True, max_length=280, unique=True),
        ),
        migrations.AlterField(
            model_name='product',
            name='price',
            field=models.DecimalField(decimal_places=2, help_text='What the customer pays.', max_digits=10),
        ),
        migrations.AlterField(
            model_name='product',
            name='stock',
            field=models.PositiveIntegerField(default=0, help_text='Used when the product has no variants.'),
        ),
        migrations.AlterField(
            model_name='product',
            name='file',
            field=models.FileField(blank=True, help_text='The download for digital products. Never shown publicly.', null=True, upload_to='product_files/'),
        ),
        migrations.AddIndex(
            model_name='product',
            index=models.Index(fields=['is_active', 'category'], name='edushop_pro_is_acti_8eaa87_idx'),
        ),
        migrations.AddIndex(
            model_name='product',
            index=models.Index(fields=['kind'], name='edushop_pro_kind_2b8dd0_idx'),
        ),
        migrations.AddIndex(
            model_name='product',
            index=models.Index(fields=['price'], name='edushop_pro_price_d6a997_idx'),
        ),
    ]
