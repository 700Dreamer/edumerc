"""
Moves existing products onto the new catalogue fields:
- `discount_price` lower than `price` becomes the selling price, and the old
  price becomes `compare_at_price` (shown crossed out);
- `is_digital` becomes `kind`;
- the single `level` string becomes a level tag;
- every product gets a unique slug.
"""
from django.db import migrations
from django.utils.text import slugify

LEVELS = (
    [('NURSERY', 'Nursery', 'PRE')]
    + [(f'P{n}', f'Primary {n}', 'PRIMARY') for n in range(1, 8)]
    + [(f'S{n}', f'Senior {n}', 'SECONDARY') for n in range(1, 7)]
    + [('Tertiary', 'Tertiary / University', 'TERTIARY')]
)


def forwards(apps, schema_editor):
    Level = apps.get_model('edushop', 'Level')
    Product = apps.get_model('edushop', 'Product')

    levels = {}
    for position, (code, name, stage) in enumerate(LEVELS):
        levels[code], _ = Level.objects.get_or_create(
            code=code, defaults={'name': name, 'stage': stage, 'position': position * 10},
        )

    used = set()
    for product in Product.objects.order_by('pk'):
        if product.is_digital:
            product.kind = 'DIGITAL'
            product.track_stock = False
        if product.discount_price is not None and product.discount_price < product.price:
            product.compare_at_price = product.price
            product.price = product.discount_price

        base = (slugify(product.title) or 'product')[:270].strip('-') or 'product'
        slug, n = base, 2
        while slug in used:
            slug = f'{base}-{n}'
            n += 1
        used.add(slug)
        product.slug = slug
        product.save()

        level = levels.get(product.level)
        if level is not None:
            product.levels.add(level)


def backwards(apps, schema_editor):
    Product = apps.get_model('edushop', 'Product')
    for product in Product.objects.prefetch_related('levels'):
        product.is_digital = product.kind == 'DIGITAL'
        if product.compare_at_price and product.compare_at_price > product.price:
            product.discount_price = product.price
            product.price = product.compare_at_price
        first = product.levels.first()
        product.level = first.code if first else 'General'
        product.save()


class Migration(migrations.Migration):

    dependencies = [
        ('edushop', '0005_catalogue'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
