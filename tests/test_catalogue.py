import io
from decimal import Decimal

import pytest

from conftest import checkout_data
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from edushop.catalogue_csv import export_products, import_products
from edushop.models import Cart, CartItem, Category, Level, Order, OrderItem, Product, ProductVariant, Subject
from tests.pesapal_mock import add_submit
from tests.factories import CategoryFactory, ProductFactory, ProductVariantFactory, UserFactory

pytestmark = pytest.mark.django_db

PRODUCTS = '/api/v1/shop/products/'


def titles(response):
    data = response.json()
    rows = data['results'] if isinstance(data, dict) else data
    return sorted(p['title'] for p in rows)


@pytest.fixture
def levels():
    # The data migration creates the standard levels
    return {lv.code: lv for lv in Level.objects.all()}


# ---------------------------------------------------------------------------
# Model rules
# ---------------------------------------------------------------------------
class TestProductModel:
    def test_slug_is_unique(self):
        a = ProductFactory(title='Maths Book')
        b = ProductFactory(title='Maths Book')
        assert a.slug == 'maths-book' and b.slug == 'maths-book-2'

    def test_sale_price(self):
        p = ProductFactory(price=Decimal('20000'), compare_at_price=Decimal('25000'))
        assert p.on_sale and p.discount_percent == 20
        p.compare_at_price = Decimal('15000')
        assert not p.on_sale and p.discount_percent == 0

    def test_stock_with_and_without_variants(self):
        p = ProductFactory(stock=0)
        assert not p.in_stock and p.available_stock == 0
        ProductVariantFactory(product=p, stock=0)
        ProductVariantFactory(product=p, stock=3)
        p = Product.objects.get(pk=p.pk)
        assert p.has_variants and p.available_stock == 3 and p.in_stock

    def test_digital_never_runs_out(self):
        p = ProductFactory(kind='DIGITAL', stock=0)
        assert p.track_stock is False and p.in_stock and p.available_stock is None

    def test_variant_price_override(self):
        v = ProductVariantFactory(product__price=Decimal('18000'), price_override=Decimal('20000'))
        assert v.price == Decimal('20000')
        assert ProductVariantFactory(product=v.product).price == Decimal('18000')

    def test_sold_product_cannot_be_deleted(self, user):
        p = ProductFactory()
        order = Order.objects.create(user=user, total_price=10, status='Paid')
        OrderItem.objects.create(order=order, product=p, quantity=1, price=10)
        from django.db.models import ProtectedError
        with pytest.raises(ProtectedError):
            p.delete()


# ---------------------------------------------------------------------------
# Catalogue API
# ---------------------------------------------------------------------------
class TestCatalogueApi:
    def test_hidden_products_and_categories(self, api_client):
        ProductFactory(title='Shown')
        hidden = ProductFactory(title='Hidden', is_active=False)
        ProductFactory(title='In hidden category', category=CategoryFactory(is_active=False))
        assert titles(api_client.get(PRODUCTS)) == ['Shown']
        assert api_client.get(f'{PRODUCTS}{hidden.pk}/').status_code == 404

    def test_detail_by_id_or_slug_without_file(self, api_client):
        p = ProductFactory(title='Past papers', kind='DIGITAL', file=SimpleUploadedFile('p.pdf', b'%PDF'))
        ProductVariantFactory(product=ProductFactory(title='Other'))
        for key in (p.pk, p.slug):
            data = api_client.get(f'{PRODUCTS}{key}/').json()
            assert data['id'] == p.pk and data['is_digital'] is True
            assert 'file' not in data
        assert 'file' not in api_client.get(PRODUCTS).json()[0]

    def test_detail_has_variants_images_breadcrumb(self, api_client):
        parent = CategoryFactory(name='Uniforms', slug='uniforms')
        child = CategoryFactory(name='Shirts', slug='shirts', parent=parent)
        p = ProductFactory(category=child, price=Decimal('18000'))
        ProductVariantFactory(product=p, name='Size 8', stock=0)
        ProductVariantFactory(product=p, name='Size 10', price_override=Decimal('20000'))
        ProductVariantFactory(product=p, name='Retired', is_active=False)
        data = api_client.get(f'{PRODUCTS}{p.slug}/').json()
        assert [v['name'] for v in data['variants']] == ['Size 8', 'Size 10']
        assert data['variants'][0]['in_stock'] is False and data['variants'][1]['price'] == '20000.00'
        assert [c['slug'] for c in data['breadcrumb']] == ['uniforms', 'shirts']
        assert data['price_from'] == '18000.00' and data['has_variants'] is True

    def test_filters(self, api_client, levels):
        books = CategoryFactory(name='Books', slug='books')
        maths_books = CategoryFactory(name='Maths', slug='maths-books', parent=books)
        maths = Subject.objects.create(name='Mathematics')
        a = ProductFactory(title='A', category=maths_books, price=Decimal('5000'), compare_at_price=Decimal('8000'))
        a.levels.add(levels['P4'])
        a.subjects.add(maths)
        ProductFactory(title='B', category=books, price=Decimal('15000'), stock=0)
        ProductFactory(title='C', price=Decimal('30000'), kind='DIGITAL', author='Okello')
        sized = ProductFactory(title='D', stock=0)
        ProductVariantFactory(product=sized, stock=2)

        assert titles(api_client.get(PRODUCTS, {'category': 'books'})) == ['A', 'B']
        assert titles(api_client.get(PRODUCTS, {'category': books.pk})) == ['A', 'B']
        assert titles(api_client.get(PRODUCTS, {'level': 'P4,S1'})) == ['A']
        assert titles(api_client.get(PRODUCTS, {'subject': 'mathematics'})) == ['A']
        assert titles(api_client.get(PRODUCTS, {'kind': 'digital'})) == ['C']
        assert titles(api_client.get(PRODUCTS, {'min_price': 10000, 'max_price': 20000})) == ['B', 'D']
        assert titles(api_client.get(PRODUCTS, {'in_stock': 1})) == ['A', 'C', 'D']
        assert titles(api_client.get(PRODUCTS, {'on_sale': 1})) == ['A']
        assert titles(api_client.get(PRODUCTS, {'q': 'okello'})) == ['C']
        assert titles(api_client.get(PRODUCTS, {'q': 'mathem'})) == ['A']
        assert titles(api_client.get(PRODUCTS, {'min_price': 'abc'})) == ['A', 'B', 'C', 'D']
        prices = [p['price'] for p in api_client.get(PRODUCTS, {'ordering': '-price'}).json()]
        assert prices == sorted(prices, key=Decimal, reverse=True)

    def test_popular_ordering(self, api_client, user):
        slow, fast = ProductFactory(title='Slow'), ProductFactory(title='Fast')
        order = Order.objects.create(user=user, total_price=1, status='Paid')
        OrderItem.objects.create(order=order, product=fast, quantity=5, price=1)
        unpaid = Order.objects.create(user=user, total_price=1, status='Pending')
        OrderItem.objects.create(order=unpaid, product=slow, quantity=50, price=1)
        assert [p['title'] for p in api_client.get(PRODUCTS, {'ordering': 'popular'}).json()] == ['Fast', 'Slow']

    def test_pagination_only_when_asked(self, api_client):
        ProductFactory.create_batch(5)
        assert isinstance(api_client.get(PRODUCTS).json(), list)
        page = api_client.get(PRODUCTS, {'page': 1, 'page_size': 2}).json()
        assert page['count'] == 5 and len(page['results']) == 2 and page['next']

    def test_facets(self, api_client, levels):
        books = CategoryFactory(name='Books', slug='books')
        child = CategoryFactory(name='Novels', slug='novels', parent=books)
        p = ProductFactory(category=child, price=Decimal('4000'))
        p.levels.add(levels['S1'])
        ProductFactory(category=books, price=Decimal('9000'), kind='DIGITAL')
        ProductFactory(is_active=False, category=books)
        data = api_client.get(f'{PRODUCTS}facets/').json()
        counts = {c['slug']: c['count'] for c in data['categories']}
        assert counts['books'] == 2 and counts['novels'] == 1
        assert data['levels'] == [{'code': 'S1', 'name': 'Senior 1', 'stage': 'SECONDARY', 'count': 1}]
        assert {k['value']: k['count'] for k in data['kinds']} == {'PHYSICAL': 1, 'DIGITAL': 1}
        assert data['price'] == {'min': Decimal('4000.00'), 'max': Decimal('9000.00')} or \
            data['price'] == {'min': '4000.00', 'max': '9000.00'}
        # Counts follow the other filters, but not the facet's own filter
        filtered = api_client.get(f'{PRODUCTS}facets/', {'kind': 'digital', 'category': 'novels'}).json()
        assert filtered['total'] == 0
        assert {k['value']: k['count'] for k in filtered['kinds']} == {'PHYSICAL': 1, 'DIGITAL': 0}

    def test_related(self, api_client):
        maths = Subject.objects.create(name='Mathematics')
        p = ProductFactory()
        p.subjects.add(maths)
        same_subject = ProductFactory(title='Same subject')
        same_subject.subjects.add(maths)
        ProductFactory(title='Same category', category=p.category)
        ProductFactory(title='Unrelated')
        data = api_client.get(f'{PRODUCTS}{p.pk}/related/').json()
        assert [d['title'] for d in data] == ['Same subject', 'Same category']

    def test_category_tree_and_products(self, api_client):
        books = CategoryFactory(name='Books', slug='books')
        child = CategoryFactory(name='Novels', slug='novels', parent=books)
        CategoryFactory(name='Hidden', slug='hidden', parent=books, is_active=False)
        ProductFactory(category=child, title='Novel')
        tree = api_client.get('/api/v1/shop/categories/', {'tree': 1}).json()
        assert [(c['slug'], [k['slug'] for k in c['children']]) for c in tree] == [('books', ['novels'])]
        flat = api_client.get('/api/v1/shop/categories/').json()
        assert {c['slug'] for c in flat} == {'books', 'novels'}
        assert titles(api_client.get('/api/v1/shop/categories/books/products/')) == ['Novel']

    def test_levels_and_subjects_lists(self, api_client, levels):
        Subject.objects.create(name='Biology')
        assert 'P1' in [lv['code'] for lv in api_client.get('/api/v1/shop/levels/').json()]
        assert api_client.get('/api/v1/shop/subjects/').json()[0]['slug'] == 'biology'

    def test_only_staff_can_change_catalogue(self, api_client, auth_client, staff_client):
        category = CategoryFactory()
        body = {'title': 'New', 'category': category.pk, 'price': '1000'}
        assert api_client.post(PRODUCTS, body).status_code == 401
        assert auth_client.post(PRODUCTS, body).status_code == 403
        assert auth_client.post('/api/v1/shop/categories/', {'name': 'x', 'slug': 'x'}).status_code == 403
        created = staff_client.post(PRODUCTS, body)
        assert created.status_code == 201 and created.json()['slug'] == 'new'
        bad = staff_client.post(PRODUCTS, {**body, 'title': 'Bad', 'compare_at_price': '500'})
        assert bad.status_code == 400 and 'compare_at_price' in bad.json()


# ---------------------------------------------------------------------------
# Sizes in the cart and at checkout
# ---------------------------------------------------------------------------
class TestVariantsInCart:
    ADD = '/api/v1/shop/cart/add_item/'

    def test_size_required_and_validated(self, auth_client):
        shirt = ProductFactory()
        size = ProductVariantFactory(product=shirt, stock=2)
        other = ProductVariantFactory()
        missing = auth_client.post(self.ADD, {'product_id': shirt.pk})
        assert missing.status_code == 400 and missing.json()['code'] == 'variant_required'
        assert auth_client.post(self.ADD, {'product_id': shirt.pk, 'variant_id': other.pk}).status_code == 400
        ok = auth_client.post(self.ADD, {'product_id': shirt.pk, 'variant_id': size.pk})
        assert ok.status_code == 200
        item = ok.json()['items'][0]
        assert item['variant'] == size.pk and item['variant_name'] == size.name

    def test_stock_limits(self, auth_client):
        size = ProductVariantFactory(stock=2)
        add = {'product_id': size.product.pk, 'variant_id': size.pk}
        assert auth_client.post(self.ADD, {**add, 'quantity': 2}).status_code == 200
        too_many = auth_client.post(self.ADD, add)
        assert too_many.status_code == 400 and too_many.json()['available'] == 2
        sold_out = ProductFactory(stock=0)
        assert auth_client.post(self.ADD, {'product_id': sold_out.pk}).json()['code'] == 'out_of_stock'
        digital = ProductFactory(kind='DIGITAL', stock=0)
        assert auth_client.post(self.ADD, {'product_id': digital.pk, 'quantity': 3}).status_code == 200

    def test_bad_input(self, auth_client):
        p = ProductFactory()
        assert auth_client.post(self.ADD, {'product_id': p.pk, 'quantity': 0}).status_code == 400
        assert auth_client.post(self.ADD, {'product_id': p.pk, 'quantity': 'x'}).status_code == 400
        assert auth_client.post(self.ADD, {'product_id': 'abc'}).status_code == 400
        hidden = ProductFactory(is_active=False)
        assert auth_client.post(self.ADD, {'product_id': hidden.pk}).status_code == 400

    def test_same_product_two_sizes_are_two_lines(self, auth_client):
        shirt = ProductFactory()
        small, large = ProductVariantFactory(product=shirt), ProductVariantFactory(product=shirt)
        auth_client.post(self.ADD, {'product_id': shirt.pk, 'variant_id': small.pk})
        auth_client.post(self.ADD, {'product_id': shirt.pk, 'variant_id': large.pk})
        auth_client.post(self.ADD, {'product_id': shirt.pk, 'variant_id': large.pk})
        assert sorted(CartItem.objects.values_list('quantity', flat=True)) == [1, 2]

    def test_checkout_uses_size_price_and_records_size(self, auth_client, pesapal, delivery):
        add_submit(pesapal)
        shirt = ProductFactory(price=Decimal('18000'))
        big = ProductVariantFactory(product=shirt, name='Size 14', price_override=Decimal('22000'))
        book = ProductFactory(price=Decimal('5000'), compare_at_price=Decimal('7000'))
        cart = Cart.objects.create(user=auth_client.user)
        CartItem.objects.create(cart=cart, product=shirt, variant=big, quantity=2)
        CartItem.objects.create(cart=cart, product=book, quantity=1)
        response = auth_client.post('/api/v1/payments/cart_checkout/initiate/', checkout_data(delivery), format='json')
        assert response.status_code == 200, response.json()
        order = Order.objects.get(user=auth_client.user)
        assert order.subtotal == Decimal('49000') and order.total_price == Decimal('52000')
        assert order.transaction.amount == Decimal('52000')
        line = order.items.get(product=shirt)
        assert line.variant_name == 'Size 14' and line.price == Decimal('22000')

    def test_checkout_blocks_hidden_and_short_stock(self, auth_client, pesapal):
        cart = Cart.objects.create(user=auth_client.user)
        item = CartItem.objects.create(cart=cart, product=ProductFactory(stock=1), quantity=3)
        response = auth_client.post('/api/v1/payments/cart_checkout/initiate/')
        assert response.status_code == 400 and response.json()['code'] == 'insufficient_stock'
        item.product.is_active = False
        item.product.save()
        response = auth_client.post('/api/v1/payments/cart_checkout/initiate/')
        assert response.json()['code'] == 'unavailable'
        assert not Order.objects.exists()


# ---------------------------------------------------------------------------
# CSV import / export
# ---------------------------------------------------------------------------
def csv_file(text):
    return io.BytesIO(text.encode('utf-8-sig'))


class TestCsvImport:
    def test_create_with_sizes_levels_subjects_and_category_path(self, levels):
        result = import_products(csv_file(
            'sku,title,category,price,compare_at_price,stock,levels,subjects,variant,variant_stock\n'
            'BK-1,Maths P4,Books,20000,25000,10,"P4, p5",Mathematics,,\n'
            'SH-1,White shirt,Uniforms > Shirts,18000,,,,,Size 8,4\n'
            'SH-1,,,,,,,,Size 10,6\n'
        ))
        assert result.ok, result.errors
        assert (result.created, result.updated, result.variants_created) == (2, 0, 2)
        book = Product.objects.get(sku='BK-1')
        assert book.compare_at_price == Decimal('25000') and book.on_sale
        assert {lv.code for lv in book.levels.all()} == {'P4', 'P5'}
        assert book.subjects.get().name == 'Mathematics'
        shirt = Product.objects.get(sku='SH-1')
        assert shirt.category.name == 'Shirts' and shirt.category.parent.name == 'Uniforms'
        assert shirt.available_stock == 10

    def test_update_keeps_blank_cells(self):
        p = ProductFactory(sku='BK-1', title='Old', price=Decimal('1000'), author='Kept')
        result = import_products(csv_file('sku,title,price,author\nBK-1,New,,\n'))
        assert result.ok and result.updated == 1
        p.refresh_from_db()
        assert (p.title, p.price, p.author) == ('New', Decimal('1000'), 'Kept')

    def test_any_error_saves_nothing(self):
        result = import_products(csv_file(
            'sku,title,category,price,levels\n'
            'OK-1,Fine,Books,1000,\n'
            'BAD-1,Bad price,Books,abc,\n'
            'BAD-2,Bad level,Books,1000,P99\n'
            ',No sku,Books,1000,\n'
            'NEW-1,,Books,1000,\n'
        ))
        assert [row for row, _ in result.errors] == [3, 4, 5, 6]
        assert 'P99' in result.errors[1][1] and 'title' in result.errors[3][1]
        assert not Product.objects.exists() and not Category.objects.exists()

    def test_dry_run_saves_nothing(self):
        result = import_products(csv_file('sku,title,category,price\nA-1,A,Books,1000\n'), dry_run=True)
        assert result.ok and result.created == 1 and 'Dry run' in result.summary()
        assert not Product.objects.exists()

    def test_digital_without_file_is_saved_with_a_warning(self):
        result = import_products(csv_file('sku,title,category,price,kind\nD-1,Papers,Digital,1000,digital\n'))
        assert result.ok and result.warnings and 'no file' in result.warnings[0][1]
        assert Product.objects.get().kind == 'DIGITAL'

    def test_bad_header(self):
        assert not import_products(csv_file('name,cost\nx,1\n')).ok
        assert 'colour' in import_products(csv_file('sku,colour\nx,red\n')).errors[0][1]

    def test_export_then_import_round_trip(self, levels):
        shirt = ProductFactory(sku='SH-1', title='Shirt')
        shirt.levels.add(levels['P1'])
        ProductVariantFactory(product=shirt, name='Size 8', stock=3, sku='SH-1-8')
        ProductFactory(sku='BK-1', title='Book')
        text = export_products(Product.objects.all())
        Product.objects.update(title='changed')
        ProductVariant.objects.update(stock=0)
        result = import_products(csv_file(text))
        assert result.ok and result.updated == 2 and result.variants_updated == 1
        assert set(Product.objects.values_list('title', flat=True)) == {'Shirt', 'Book'}
        assert ProductVariant.objects.get().stock == 3


# ---------------------------------------------------------------------------
# Shop admin CRUD
# ---------------------------------------------------------------------------
def inline_management(prefix, total=0, initial=0):
    return {f'{prefix}-TOTAL_FORMS': str(total), f'{prefix}-INITIAL_FORMS': str(initial),
            f'{prefix}-MIN_NUM_FORMS': '0', f'{prefix}-MAX_NUM_FORMS': '1000'}


class TestShopAdmin:
    def product_form(self, category, **extra):
        data = {
            'title': 'School shirt', 'slug': '', 'category': category.pk, 'kind': 'PHYSICAL', 'sku': 'SH-9',
            'is_active': 'on', 'price': '18000', 'compare_at_price': '', 'track_stock': 'on', 'stock': '0',
            'short_description': '', 'description': '', 'author': '', 'language': 'English',
            **inline_management('variants', total=2), **inline_management('images'), **inline_management('club_links'),
            'variants-0-name': 'Size 8', 'variants-0-stock': '5', 'variants-0-is_active': 'on',
            'variants-0-position': '0', 'variants-0-sku': '', 'variants-0-price_override': '',
            'variants-1-name': 'Size 10', 'variants-1-stock': '2', 'variants-1-is_active': 'on',
            'variants-1-position': '1', 'variants-1-sku': '', 'variants-1-price_override': '20000',
        }
        data.update(extra)
        return data

    def test_pages_load(self, admin_client):
        p = ProductFactory()
        ProductVariantFactory(product=p)
        for url in [
            reverse('admin:edushop_product_changelist'), reverse('admin:edushop_product_add'),
            reverse('admin:edushop_product_change', args=[p.pk]), reverse('admin:edushop_product_import'),
            reverse('admin:edushop_category_changelist'), reverse('admin:edushop_level_changelist'),
            reverse('admin:edushop_subject_changelist'),
            reverse('admin:edushop_product_changelist') + '?stock=out',
            reverse('admin:edushop_product_changelist') + '?stock=low',
        ]:
            assert admin_client.get(url).status_code == 200, url

    def test_add_edit_delete_product_with_sizes(self, admin_client):
        category = CategoryFactory()
        response = admin_client.post(reverse('admin:edushop_product_add'), self.product_form(category))
        assert response.status_code == 302, response.context['adminform'].form.errors if response.context else ''
        product = Product.objects.get(sku='SH-9')
        assert product.slug == 'school-shirt' and product.available_stock == 7
        assert product.variants.get(name='Size 10').price == Decimal('20000')

        change_url = reverse('admin:edushop_product_change', args=[product.pk])
        v8, v10 = product.variants.order_by('position')
        edit = self.product_form(category, title='School shirt (white)', slug=product.slug,
                                 **inline_management('variants', total=2, initial=2))
        edit.update({'variants-0-id': v8.pk, 'variants-0-product': product.pk, 'variants-0-stock': '9',
                     'variants-1-id': v10.pk, 'variants-1-product': product.pk, 'variants-1-DELETE': 'on'})
        assert admin_client.post(change_url, edit).status_code == 302
        product.refresh_from_db()
        assert product.title == 'School shirt (white)' and list(product.variants.values_list('stock', flat=True)) == [9]

        delete_url = reverse('admin:edushop_product_delete', args=[product.pk])
        assert admin_client.post(delete_url, {'post': 'yes'}).status_code == 302
        assert not Product.objects.filter(pk=product.pk).exists()

    def test_form_validation(self, admin_client):
        category = CategoryFactory()
        bad_price = admin_client.post(reverse('admin:edushop_product_add'),
                                      self.product_form(category, compare_at_price='100'))
        assert bad_price.status_code == 200 and 'compare_at_price' in bad_price.context['adminform'].form.errors
        no_file = admin_client.post(reverse('admin:edushop_product_add'),
                                    self.product_form(category, kind='DIGITAL', sku='D-1'))
        assert 'file' in no_file.context['adminform'].form.errors

    def test_sold_product_delete_is_refused(self, admin_client, user):
        p = ProductFactory()
        order = Order.objects.create(user=user, total_price=10, status='Paid')
        OrderItem.objects.create(order=order, product=p, quantity=1, price=10)
        response = admin_client.post(reverse('admin:edushop_product_delete', args=[p.pk]), {'post': 'yes'})
        assert response.status_code == 200  # Django shows the "protected" page
        assert Product.objects.filter(pk=p.pk).exists()

    def test_bulk_edit_in_list(self, admin_client):
        a, b = ProductFactory(price=Decimal('1000')), ProductFactory(price=Decimal('2000'))
        rows = sorted([a, b], key=lambda p: p.created_at, reverse=True)
        data = {**inline_management('form', total=2, initial=2), '_save': 'Save'}
        for i, p in enumerate(rows):
            data.update({f'form-{i}-id': p.pk, f'form-{i}-price': '5000', f'form-{i}-compare_at_price': '',
                         f'form-{i}-stock': '7', f'form-{i}-is_active': 'on'})
        assert admin_client.post(reverse('admin:edushop_product_changelist'), data).status_code == 302
        assert set(Product.objects.values_list('price', 'stock')) == {(Decimal('5000'), 7)}

    def test_bulk_actions(self, admin_client):
        a = ProductFactory(price=Decimal('10000'))
        v = ProductVariantFactory(product=a, price_override=Decimal('12000'))
        url = reverse('admin:edushop_product_changelist')
        confirm = admin_client.post(url, {'action': 'change_prices', '_selected_action': [a.pk]})
        assert confirm.status_code == 200 and b'Change prices' in confirm.content
        admin_client.post(url, {'action': 'change_prices', '_selected_action': [a.pk], 'apply': '1',
                                'percent': '-20', 'keep_old_price': 'on', 'round_to': '100'})
        a.refresh_from_db()
        v.refresh_from_db()
        assert (a.price, a.compare_at_price, v.price_override) == (Decimal('8000'), Decimal('10000'), Decimal('9600'))

        admin_client.post(url, {'action': 'deactivate', '_selected_action': [a.pk]})
        assert not Product.objects.get(pk=a.pk).is_active
        export = admin_client.post(url, {'action': 'export_csv', '_selected_action': [a.pk]})
        assert export['Content-Type'].startswith('text/csv') and v.name.encode() in export.content

    def test_csv_import_page(self, admin_client):
        url = reverse('admin:edushop_product_import')
        upload = lambda dry: {'file': SimpleUploadedFile('p.csv', b'sku,title,category,price\nA-1,A,Books,1000\n'),
                              **({'dry_run': 'on'} if dry else {})}
        checked = admin_client.post(url, upload(True))
        assert checked.status_code == 200 and b'Dry run' in checked.content and not Product.objects.exists()
        saved = admin_client.post(url, upload(False))
        assert saved.status_code == 302 and Product.objects.get().sku == 'A-1'
        assert admin_client.get(reverse('admin:edushop_product_import_template')).content.startswith(b'sku,')

    def test_category_crud(self, admin_client):
        add = admin_client.post(reverse('admin:edushop_category_add'),
                                {'name': 'Stationery', 'slug': 'stationery', 'position': 0, 'is_active': 'on'})
        assert add.status_code == 302
        category = Category.objects.get(slug='stationery')
        ProductFactory(category=category)
        response = admin_client.post(reverse('admin:edushop_category_delete', args=[category.pk]), {'post': 'yes'})
        assert response.status_code == 200 and Category.objects.filter(pk=category.pk).exists()
