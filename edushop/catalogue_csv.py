"""
Import and export the product catalogue as CSV.

One row per product, or one row per variant (size) for products that have
variants: rows with the same `sku` belong to the same product. On update,
empty cells leave the current value unchanged. An import is all-or-nothing:
if any row has an error, nothing is saved.
"""
import csv
import io
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils.text import slugify

from .models import Category, Level, Product, ProductVariant, Subject

COLUMNS = [
    'sku', 'title', 'category', 'kind', 'price', 'compare_at_price', 'stock', 'track_stock',
    'levels', 'subjects', 'author', 'language', 'short_description', 'description',
    'is_active', 'is_featured', 'variant', 'variant_sku', 'variant_price', 'variant_stock',
]
REQUIRED_ON_CREATE = ('title', 'category', 'price')
TRUE = {'1', 'true', 'yes', 'y'}
FALSE = {'0', 'false', 'no', 'n'}


class RowError(ValueError):
    pass


@dataclass
class ImportResult:
    created: int = 0
    updated: int = 0
    variants_created: int = 0
    variants_updated: int = 0
    rows: int = 0
    errors: list = field(default_factory=list)  # (row number, message)
    warnings: list = field(default_factory=list)  # (row number, message); saved anyway
    dry_run: bool = False

    @property
    def ok(self):
        return not self.errors

    def summary(self):
        if self.errors:
            return f'{len(self.errors)} error(s); nothing was saved.'
        prefix = 'Dry run: would have ' if self.dry_run else ''
        return (f'{prefix}{self.created} product(s) created, {self.updated} updated, '
                f'{self.variants_created} size/variant(s) created, {self.variants_updated} updated '
                f'from {self.rows} row(s).')


def _decimal(value, name):
    try:
        amount = Decimal(value.replace(',', '').strip())
    except (InvalidOperation, AttributeError):
        raise RowError(f'{name} "{value}" is not a number')
    if amount < 0:
        raise RowError(f'{name} cannot be negative')
    return amount


def _int(value, name):
    try:
        number = int(Decimal(value.replace(',', '').strip()))
    except (InvalidOperation, ValueError):
        raise RowError(f'{name} "{value}" is not a whole number')
    if number < 0:
        raise RowError(f'{name} cannot be negative')
    return number


def _bool(value, name):
    v = value.strip().lower()
    if v in TRUE:
        return True
    if v in FALSE:
        return False
    raise RowError(f'{name} must be yes or no, not "{value}"')


def _split(value):
    return [part.strip() for part in value.replace(';', ',').split(',') if part.strip()]


def _category(value):
    """Find a category by slug or name, or a path like "Uniforms > Shirts"; create it if missing."""
    parent = None
    for name in [p.strip() for p in value.split('>') if p.strip()]:
        found = (Category.objects.filter(slug=name, parent=parent).first()
                 or Category.objects.filter(name__iexact=name, parent=parent).first())
        if found is None and parent is None:
            found = Category.objects.filter(slug=name).first()
        if found is None:
            base = slugify(name) or 'category'
            slug, n = base, 2
            while Category.objects.filter(slug=slug).exists():
                slug = f'{base}-{n}'
                n += 1
            found = Category.objects.create(name=name, slug=slug, parent=parent)
        parent = found
    if parent is None:
        raise RowError('category is empty')
    return parent


def _levels(value):
    by_code = {lv.code.upper(): lv for lv in Level.objects.all()}
    levels = []
    for code in _split(value):
        level = by_code.get(code.upper())
        if level is None:
            raise RowError(f'unknown level "{code}" (add it under Levels first)')
        levels.append(level)
    return levels


def _subjects(value):
    subjects = []
    for name in _split(value):
        subject = Subject.objects.filter(name__iexact=name).first() or Subject.objects.create(name=name)
        subjects.append(subject)
    return subjects


def _kind(value):
    v = value.strip().upper()
    if v in ('PHYSICAL', 'DIGITAL'):
        return v
    raise RowError(f'kind must be physical or digital, not "{value}"')


def import_products(file_obj, *, dry_run=False):
    """Import from a text or bytes file object. Returns an ImportResult."""
    raw = file_obj.read()
    if isinstance(raw, bytes):
        raw = raw.decode('utf-8-sig')
    reader = csv.DictReader(io.StringIO(raw))
    result = ImportResult(dry_run=dry_run)
    if not reader.fieldnames or 'sku' not in [f.strip() for f in reader.fieldnames]:
        result.errors.append((1, 'The file needs a header row with at least a "sku" column.'))
        return result
    unknown = set(f.strip() for f in reader.fieldnames) - set(COLUMNS)
    if unknown:
        result.errors.append((1, f'Unknown column(s): {", ".join(sorted(unknown))}'))
        return result

    seen_products = {}
    with transaction.atomic():
        for number, row in enumerate(reader, start=2):
            row = {k.strip(): (v or '').strip() for k, v in row.items() if k}
            if not any(row.values()):
                continue
            result.rows += 1
            try:
                with transaction.atomic():
                    product = _import_row(row, result, seen_products)
                if product.is_digital and not product.file:
                    result.warnings.append((number, f'"{product.title}" is digital but has no file yet. '
                                                    'Upload it in the product page before selling it.'))
            except RowError as exc:
                result.errors.append((number, str(exc)))
            except Exception as exc:  # unexpected database error on this row
                result.errors.append((number, f'could not save: {exc}'))
        if result.errors or dry_run:
            transaction.set_rollback(True)
    return result


def _import_row(row, result, seen_products):
    sku = row.get('sku', '')
    if not sku:
        raise RowError('sku is required')

    product = seen_products.get(sku) or Product.objects.filter(sku=sku).first()
    creating = product is None
    if creating:
        missing = [c for c in REQUIRED_ON_CREATE if not row.get(c)]
        if missing:
            raise RowError(f'new product needs: {", ".join(missing)}')
        product = Product(sku=sku)

    if row.get('title'):
        product.title = row['title']
    if row.get('category'):
        product.category = _category(row['category'])
    if row.get('kind'):
        product.kind = _kind(row['kind'])
    if row.get('price'):
        product.price = _decimal(row['price'], 'price')
    if 'compare_at_price' in row and row['compare_at_price'] != '':
        product.compare_at_price = _decimal(row['compare_at_price'], 'compare_at_price') or None
    if row.get('stock'):
        product.stock = _int(row['stock'], 'stock')
    if row.get('track_stock'):
        product.track_stock = _bool(row['track_stock'], 'track_stock')
    for text in ('author', 'language', 'short_description', 'description'):
        if row.get(text):
            setattr(product, text, row[text])
    if row.get('is_active'):
        product.is_active = _bool(row['is_active'], 'is_active')
    if row.get('is_featured'):
        product.is_featured = _bool(row['is_featured'], 'is_featured')
    if product.compare_at_price is not None and product.compare_at_price <= product.price:
        product.compare_at_price = None

    product.save()
    if sku not in seen_products:
        if creating:
            result.created += 1
        else:
            result.updated += 1
        seen_products[sku] = product

    if row.get('levels'):
        product.levels.set(_levels(row['levels']))
    if row.get('subjects'):
        product.subjects.set(_subjects(row['subjects']))

    if row.get('variant'):
        _import_variant(product, row, result)
    elif any(row.get(c) for c in ('variant_sku', 'variant_price', 'variant_stock')):
        raise RowError('variant columns are filled but "variant" (the size name) is empty')
    return product


def _import_variant(product, row, result):
    name = row['variant']
    variant = product.variants.filter(name__iexact=name).first()
    if variant is None and row.get('variant_sku'):
        other = ProductVariant.objects.filter(sku=row['variant_sku']).exclude(product=product).first()
        if other:
            raise RowError(f'variant_sku {row["variant_sku"]} already belongs to "{other}"')
    created = variant is None
    if created:
        variant = ProductVariant(product=product, name=name, position=product.variants.count())
    if row.get('variant_sku'):
        variant.sku = row['variant_sku']
    if row.get('variant_price'):
        variant.price_override = _decimal(row['variant_price'], 'variant_price')
    if row.get('variant_stock'):
        variant.stock = _int(row['variant_stock'], 'variant_stock')
    variant.save()
    if created:
        result.variants_created += 1
    else:
        result.variants_updated += 1


def export_products(queryset):
    """CSV text in the import format (one row per variant where there are variants)."""
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=COLUMNS)
    writer.writeheader()
    queryset = queryset.select_related('category__parent').prefetch_related('levels', 'subjects', 'variants')
    for p in queryset:
        base = {
            'sku': p.sku or '', 'title': p.title,
            'category': ' > '.join(c.name for c in p.category.breadcrumb()),
            'kind': p.kind.lower(), 'price': p.price, 'compare_at_price': p.compare_at_price or '',
            'stock': p.stock, 'track_stock': 'yes' if p.track_stock else 'no',
            'levels': ', '.join(lv.code for lv in p.levels.all()),
            'subjects': ', '.join(s.name for s in p.subjects.all()),
            'author': p.author, 'language': p.language,
            'short_description': p.short_description, 'description': p.description,
            'is_active': 'yes' if p.is_active else 'no', 'is_featured': 'yes' if p.is_featured else 'no',
        }
        variants = list(p.variants.all())
        if not variants:
            writer.writerow(base)
        for v in variants:
            writer.writerow({**base, 'variant': v.name, 'variant_sku': v.sku or '',
                             'variant_price': v.price_override if v.price_override is not None else '',
                             'variant_stock': v.stock})
    return out.getvalue()


def template_csv():
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=COLUMNS)
    writer.writeheader()
    writer.writerow({'sku': 'BOOK-MTC-P4', 'title': 'Primary Mathematics Book 4', 'category': 'Textbooks',
                     'kind': 'physical', 'price': '20000', 'compare_at_price': '25000', 'stock': '40',
                     'levels': 'P4', 'subjects': 'Mathematics', 'author': 'MK Publishers',
                     'language': 'English', 'is_active': 'yes'})
    for size, stock in (('Size 8', 10), ('Size 10', 12)):
        writer.writerow({'sku': 'UNI-SHIRT-WHT', 'title': 'White school shirt', 'category': 'Uniforms > Shirts',
                         'kind': 'physical', 'price': '18000', 'is_active': 'yes',
                         'variant': size, 'variant_stock': stock})
    return out.getvalue()
