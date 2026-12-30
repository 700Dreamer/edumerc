from decimal import Decimal
from io import StringIO
from unittest import mock

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from edushop import library
from edushop import orders as order_service
from edushop.models import Booklist, BooklistItem, Cart, ClubProduct, Level, LibraryItem, Order, Product, Subject
from edupedia.models import School
from tests.factories import ClubFactory, ProductFactory, ProductVariantFactory, TransactionFactory, UserFactory
from tests.test_orders import CHECKOUT, ORDERS, fill_cart, fund

pytestmark = pytest.mark.django_db

LIBRARY = '/api/v1/shop/library/'
CART_ITEMS = '/api/v1/shop/cart/items/'
PRODUCTS = '/api/v1/shop/products/'
BOOKLISTS = '/api/v1/shop/booklists/'


def digital(title='Past papers', content=b'%PDF-1.4 test', **extra):
    product = ProductFactory(title=title, kind=Product.KIND_DIGITAL, track_stock=False, price=Decimal('5000'),
                             **extra)
    if content is not None:
        product.file.save('papers.pdf', ContentFile(content))
    return product


def buy_with_wallet(client, *products):
    fill_cart(client.user, *[(p, 1) for p in products])
    fund(client.user, 50000)
    body = client.post(CHECKOUT, {'use_wallet': True}, format='json').json()
    return Order.objects.get(code=body['order_code'])


# ---------------------------------------------------------------------------
# Library and downloads
# ---------------------------------------------------------------------------
class TestLibrary:
    def test_paying_grants_the_download(self, auth_client):
        product = digital()
        order = buy_with_wallet(auth_client, product)
        assert order.status == Order.COMPLETED
        entry = LibraryItem.objects.get(user=auth_client.user, product=product)
        assert entry.order_item.order == order
        data = auth_client.get(LIBRARY).json()
        assert [row['product']['title'] for row in data] == ['Past papers']
        assert data[0]['filename'] == 'papers.pdf' and data[0]['file_ready'] is True
        assert data[0]['order_code'] == order.code
        # The order page links each download to its library entry.
        item = auth_client.get(f'{ORDERS}{order.code}/').json()['items'][0]
        assert item['library_item'] == entry.pk

    def test_unpaid_order_grants_nothing(self, auth_client, delivery, pesapal):
        from tests.pesapal_mock import add_submit
        add_submit(pesapal)
        fill_cart(auth_client.user, (digital(), 1))
        auth_client.post(CHECKOUT, {}, format='json')
        assert not LibraryItem.objects.exists()
        assert auth_client.get(LIBRARY).json() == []

    def test_download_link_streams_the_file(self, auth_client, api_client):
        product = digital(content=b'%PDF-1.4 real bytes')
        buy_with_wallet(auth_client, product)
        entry = LibraryItem.objects.get()
        link = auth_client.post(f'{LIBRARY}{entry.pk}/download/').json()
        assert link['expires_in'] == 300 and link['filename'] == 'papers.pdf'
        assert '/api/v1/shop/files/' in link['url'] and 'product_files' not in link['url']
        # The link works without being signed in (the browser opens it directly).
        response = api_client.get(link['url'].split('testserver')[1])
        assert response.status_code == 200
        assert b''.join(response.streaming_content) == b'%PDF-1.4 real bytes'
        assert 'attachment; filename="papers.pdf"' in response['Content-Disposition']
        entry.refresh_from_db()
        assert entry.download_count == 1 and entry.last_downloaded_at

    def test_link_expires_and_cannot_be_forged(self, auth_client, api_client):
        buy_with_wallet(auth_client, digital())
        entry = LibraryItem.objects.get()
        url = auth_client.post(f'{LIBRARY}{entry.pk}/download/').json()['url'].split('testserver')[1]
        with override_settings(SHOP_DOWNLOAD_LINK_SECONDS=-1):
            assert api_client.get(url).status_code == 410
        assert api_client.get(url[:-3] + 'xx/').status_code == 404

    def test_other_customers_cannot_use_my_library(self, auth_client):
        buy_with_wallet(auth_client, digital())
        entry = LibraryItem.objects.get()
        other = auth_client.__class__()
        other.force_authenticate(UserFactory())
        assert other.post(f'{LIBRARY}{entry.pk}/download/').status_code == 404
        assert other.get(LIBRARY).json() == []

    def test_revoked_download_stops_working(self, auth_client, api_client):
        buy_with_wallet(auth_client, digital())
        entry = LibraryItem.objects.get()
        url = auth_client.post(f'{LIBRARY}{entry.pk}/download/').json()['url'].split('testserver')[1]
        LibraryItem.objects.update(revoked_at=timezone.now(), revoke_reason='Refunded')
        assert auth_client.post(f'{LIBRARY}{entry.pk}/download/').status_code == 403
        assert api_client.get(url).status_code == 404  # an already issued link dies too

    def test_missing_file_is_reported(self, auth_client):
        buy_with_wallet(auth_client, digital(content=None))
        entry = LibraryItem.objects.get()
        response = auth_client.post(f'{LIBRARY}{entry.pk}/download/')
        assert response.status_code == 409 and response.json()['code'] == 'file_missing'

    def test_signed_url_when_private_bucket_is_set(self, auth_client):
        buy_with_wallet(auth_client, digital())
        entry = LibraryItem.objects.get()
        with override_settings(GCS_PRIVATE_BUCKET_NAME='private-bucket'), \
                mock.patch.object(library.private_storage, 'url', return_value='https://signed.example/x') as url:
            link = auth_client.post(f'{LIBRARY}{entry.pk}/download/').json()
        assert link['url'] == 'https://signed.example/x'
        assert url.call_args.kwargs['parameters'] == {'response_disposition': 'attachment; filename="papers.pdf"'}

    def test_reversed_payment_revokes(self, auth_client):
        order = buy_with_wallet(auth_client, digital())
        order_service.payment_reversed(order, TransactionFactory(user=auth_client.user))
        entry = LibraryItem.objects.get()
        assert entry.revoked_at and 'reversed' in entry.revoke_reason

    def test_product_api_never_shows_the_file(self, auth_client):
        product = digital()
        for url in (PRODUCTS, f'{PRODUCTS}{product.slug}/'):
            assert 'product_files' not in auth_client.get(url).content.decode()

    def test_files_get_unguessable_paths(self):
        product = digital()
        name = product.file.name
        assert name.startswith('product_files/') and len(name.split('/')[1]) == 32


class TestOwnedDownloadsInCart:
    def test_cannot_add_owned_download(self, auth_client):
        product = digital()
        buy_with_wallet(auth_client, product)
        response = auth_client.post(CART_ITEMS, {'product_id': product.pk}, format='json')
        assert response.status_code == 400 and response.json()['code'] == 'owned'

    def test_owned_line_already_in_cart_blocks_checkout(self, auth_client):
        product = digital()
        LibraryItem.objects.create(user=auth_client.user, product=product)
        fill_cart(auth_client.user, (product, 1), (ProductFactory(), 1))
        cart = auth_client.get('/api/v1/shop/cart/').json()
        line = next(i for i in cart['items'] if i['product'] == product.pk)
        assert line['status'] == 'owned' and 'My Library' in line['message']
        assert cart['can_checkout'] is False and cart['total'] == '10000.00'
        response = auth_client.post(CHECKOUT, {'use_wallet': True}, format='json')
        assert response.status_code == 400 and response.json()['code'] == 'owned'

    def test_revoked_download_can_be_bought_again(self, auth_client):
        product = digital()
        LibraryItem.objects.create(user=auth_client.user, product=product, revoked_at=timezone.now())
        assert auth_client.post(CART_ITEMS, {'product_id': product.pk}, format='json').status_code == 201
        Cart.objects.get(user=auth_client.user).items.all().delete()
        buy_with_wallet(auth_client, product)
        assert LibraryItem.objects.get().revoked_at is None


class TestSecureFilesCommand:
    def test_moves_old_public_files(self):
        product = ProductFactory(kind=Product.KIND_DIGITAL, track_stock=False)
        default_storage.save('product_files/old.pdf', ContentFile(b'old'))
        Product.objects.filter(pk=product.pk).update(file='product_files/old.pdf')
        out = StringIO()
        call_command('secure_product_files', stdout=out)  # dry run changes nothing
        assert Product.objects.get(pk=product.pk).file.name == 'product_files/old.pdf'
        call_command('secure_product_files', '--apply', stdout=out)
        new_name = Product.objects.get(pk=product.pk).file.name
        assert new_name != 'product_files/old.pdf' and new_name.endswith('/old.pdf')
        assert not default_storage.exists('product_files/old.pdf')
        assert default_storage.open(new_name).read() == b'old'


# ---------------------------------------------------------------------------
# Clubs
# ---------------------------------------------------------------------------
@pytest.fixture
def club_setup(db):
    from educlubs.models import Level as ClubLevel, Section, Subject as ClubSubject
    section = Section.objects.get_or_create(name='Primary')[0]
    level = ClubLevel.objects.filter(name='P.5').first() or ClubLevel.objects.create(name='P.5', section=section)
    subject = ClubSubject.objects.create(name='Science', level=level)
    club = ClubFactory(level=level, subject=subject, name='Young Scientists')
    shop_level = Level.objects.get_or_create(code='P5', defaults={'name': 'Primary 5'})[0]
    shop_subject = Subject.objects.get_or_create(name='Science')[0]
    match = ProductFactory(title='Science P5 workbook')
    match.levels.add(shop_level)
    match.subjects.add(shop_subject)
    other_level = ProductFactory(title='Science P6 workbook')
    other_level.subjects.add(shop_subject)
    kit = ProductFactory(title='Circuit kit')
    pin = ProductFactory(title='Lab coat')
    ClubProduct.objects.create(club=club, product=kit, role=ClubProduct.KIT, note='Week 3 project')
    ClubProduct.objects.create(club=club, product=pin, role=ClubProduct.RECOMMENDED)
    return {'club': club, 'match': match, 'kit': kit, 'pin': pin, 'other': other_level}


class TestClubProducts:
    def test_club_products(self, auth_client, club_setup):
        club = club_setup['club']
        data = auth_client.get(f'/api/v1/shop/clubs/{club.pk}/products/').json()
        assert [k['product']['title'] for k in data['kits']] == ['Circuit kit']
        assert data['kits'][0]['note'] == 'Week 3 project'
        assert [r['product']['title'] for r in data['recommended']] == ['Lab coat']
        assert [p['title'] for p in data['related']] == ['Science P5 workbook']

    def test_hidden_products_left_out(self, auth_client, club_setup):
        Product.objects.filter(pk=club_setup['kit'].pk).update(is_active=False)
        data = auth_client.get(f'/api/v1/shop/clubs/{club_setup["club"].pk}/products/').json()
        assert data['kits'] == []

    def test_club_without_subject_gets_only_pins(self, auth_client, club_setup):
        club = club_setup['club']
        club.subject = None
        club.save()
        data = auth_client.get(f'/api/v1/shop/clubs/{club.pk}/products/').json()
        assert data['related'] == [] and len(data['kits']) == 1

    def test_club_filter_and_used_in_clubs(self, auth_client, club_setup):
        club = club_setup['club']
        titles = {p['title'] for p in auth_client.get(f'{PRODUCTS}?club={club.pk}').json()}
        assert titles == {'Circuit kit', 'Lab coat', 'Science P5 workbook'}
        detail = auth_client.get(f'{PRODUCTS}{club_setup["kit"].slug}/').json()
        assert detail['clubs'] == [{'id': club.pk, 'name': 'Young Scientists', 'icon': club.icon, 'role': 'KIT',
                                    'role_label': 'Practical kit', 'note': 'Week 3 project'}]


# ---------------------------------------------------------------------------
# Booklists
# ---------------------------------------------------------------------------
@pytest.fixture
def booklist(db):
    school = School.objects.create(name='Hill School', slug='hill-school', location='Ntinda')
    pens = ProductFactory(title='Pens', price=Decimal('2000'))
    book = ProductFactory(title='Atlas', price=Decimal('30000'))
    shirt = ProductFactory(title='Shirt', price=Decimal('18000'))
    size10 = ProductVariantFactory(product=shirt, name='Size 10', stock=5)
    ProductVariantFactory(product=shirt, name='Size 12', stock=5)
    sweater = ProductFactory(title='Sweater', price=Decimal('25000'))
    sweater_s = ProductVariantFactory(product=sweater, name='Small', stock=5)
    booklist = Booklist.objects.create(school=school, title='P.5 requirements', year=2027, term='1')
    items = {
        'pens': BooklistItem.objects.create(booklist=booklist, product=pens, quantity=3, position=1),
        'book': BooklistItem.objects.create(booklist=booklist, product=book, is_required=False, position=2),
        'shirt': BooklistItem.objects.create(booklist=booklist, product=shirt, quantity=2, position=3),
        'sweater': BooklistItem.objects.create(booklist=booklist, product=sweater, variant=sweater_s, position=4),
    }
    Booklist.objects.create(school=school, title='Old list', is_active=False)
    return {'school': school, 'booklist': booklist, 'items': items, 'size10': size10}


class TestBooklists:
    def test_list_by_school_id_or_slug(self, auth_client, booklist):
        for key in (booklist['school'].pk, 'hill-school'):
            data = auth_client.get(f'{BOOKLISTS}?school={key}').json()
            assert [b['title'] for b in data] == ['P.5 requirements']
        row = data[0]
        assert row['item_count'] == 4 and row['term_label'] == 'Term 1'
        assert row['estimated_total'] == f'{3 * 2000 + 30000 + 2 * 18000 + 25000:.2f}'
        assert auth_client.get(f'{BOOKLISTS}?school=nope').json() == []

    def test_detail_states(self, auth_client, booklist):
        data = auth_client.get(f'{BOOKLISTS}{booklist["booklist"].pk}/').json()
        by_title = {i['product']['title']: i for i in data['items']}
        assert by_title['Shirt']['status'] == 'choose' and len(by_title['Shirt']['options']) == 2
        assert by_title['Sweater']['status'] == 'ok' and by_title['Sweater']['variant']['name'] == 'Small'
        assert by_title['Atlas']['is_required'] is False

    def test_add_all_skips_items_needing_a_size(self, auth_client, booklist):
        url = f'{BOOKLISTS}{booklist["booklist"].pk}/add-to-cart/'
        data = auth_client.post(url, {}, format='json').json()
        assert {a['title'] for a in data['added']} == {'Pens', 'Atlas', 'Sweater'}
        assert data['skipped'] == [{'item': booklist['items']['shirt'].pk, 'title': 'Shirt',
                                    'reason': 'Choose a size or option first.'}]
        assert data['cart']['item_count'] == 3 + 1 + 1
        # Pressing again doesn't double anything.
        again = auth_client.post(url, {}, format='json').json()
        assert again['cart']['item_count'] == 5 and all(a['added'] == 0 for a in again['added'])

    def test_add_selected_with_size(self, auth_client, booklist):
        items = booklist['items']
        data = auth_client.post(f'{BOOKLISTS}{booklist["booklist"].pk}/add-to-cart/', {'items': [
            {'item': items['shirt'].pk, 'variant': booklist['size10'].pk},
            {'item': items['pens'].pk, 'quantity': 5},
        ]}, format='json').json()
        lines = {(i['product_details']['title'], i['variant_name']): i['quantity'] for i in data['cart']['items']}
        assert lines == {('Shirt', 'Size 10'): 2, ('Pens', ''): 5}

    def test_stock_problems_are_reported_not_fatal(self, auth_client, booklist):
        Product.objects.filter(title='Pens').update(stock=1)
        data = auth_client.post(f'{BOOKLISTS}{booklist["booklist"].pk}/add-to-cart/', {}, format='json').json()
        assert any(s['title'] == 'Pens' and 'left' in s['reason'] for s in data['skipped'])
        assert {a['title'] for a in data['added']} == {'Atlas', 'Sweater'}

    def test_inactive_list_hidden_and_login_needed_to_add(self, api_client, auth_client, booklist):
        hidden = Booklist.objects.get(title='Old list')
        assert auth_client.get(f'{BOOKLISTS}{hidden.pk}/').status_code == 404
        assert api_client.post(f'{BOOKLISTS}{booklist["booklist"].pk}/add-to-cart/').status_code == 401

    def test_school_filter_on_products(self, auth_client, booklist):
        titles = {p['title'] for p in auth_client.get(f'{PRODUCTS}?school=hill-school').json()}
        assert titles == {'Pens', 'Atlas', 'Shirt', 'Sweater'}


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------
class TestAdmin:
    def test_pages(self, admin_client, club_setup, booklist):
        buyer = UserFactory()
        LibraryItem.objects.create(user=buyer, product=digital())
        for name in ('edushop_libraryitem', 'edushop_clubproduct', 'edushop_booklist'):
            assert admin_client.get(reverse(f'admin:{name}_changelist')).status_code == 200
            assert admin_client.get(reverse(f'admin:{name}_add')).status_code == 200
        assert admin_client.get(reverse('admin:edushop_booklist_change',
                                        args=[booklist['booklist'].pk])).status_code == 200
        page = admin_client.get(reverse('admin:educlubs_club_change', args=[club_setup['club'].pk]))
        assert page.status_code == 200 and b'Shop products' in page.content
        page = admin_client.get(reverse('admin:edushop_product_change', args=[club_setup['kit'].pk]))
        assert b'Used in clubs' in page.content

    def test_revoke_restore_and_duplicate(self, admin_client, booklist):
        entry = LibraryItem.objects.create(user=UserFactory(), product=digital())
        url = reverse('admin:edushop_libraryitem_changelist')
        admin_client.post(url, {'action': 'revoke', '_selected_action': [entry.pk]})
        entry.refresh_from_db()
        assert entry.revoked_at is not None
        admin_client.post(url, {'action': 'restore', '_selected_action': [entry.pk]})
        entry.refresh_from_db()
        assert entry.revoked_at is None
        admin_client.post(reverse('admin:edushop_booklist_changelist'),
                          {'action': 'duplicate', '_selected_action': [booklist['booklist'].pk]})
        copy = Booklist.objects.get(title='P.5 requirements (copy)')
        assert copy.is_active is False and copy.items.count() == 4
