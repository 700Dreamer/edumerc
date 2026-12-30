"""Search across the platform: what is found, what must never show, and what happens without the language model."""
import datetime

import pytest

from edufundme.models import Scholarship
from edupedia.models import School
from educlubs.club_models import Note
from search import finder, index, meaning
from search.glossary import in_english
from search.models import SearchEntry
from tests.factories import CategoryFactory, ClubFactory, CoachFactory, ProductFactory, UserFactory

pytestmark = pytest.mark.django_db

SUBJECTS = [('fraction', 'half', 'divide'), ('plant', 'photosynthesis', 'leaf'), ('shirt', 'uniform')]


def stand_in(texts):
    """Texts about the same subject point the same way; anything else points nowhere near."""
    vectors = []
    for text in texts:
        hits = [float(any(word in text.lower() for word in words)) for words in SUBJECTS]
        vector = hits + [0.0] * (meaning.SIZE - len(hits) - 1) + [0.0 if any(hits) else 1.0]
        length = sum(value * value for value in vector) ** 0.5
        vectors.append([value / length for value in vector])
    return vectors


@pytest.fixture
def by_meaning(monkeypatch):
    if not index.has_vectors():
        pytest.skip('this Postgres has no pgvector extension')
    monkeypatch.setattr(meaning, 'ready', lambda wait=False: True)
    monkeypatch.setattr(meaning, 'embed', stand_in)


@pytest.fixture
def search(api_client):
    def run(text):
        response = api_client.get('/api/v1/search/', {'q': text})
        assert response.status_code == 200
        return response.data['results']
    return run


def titles(results):
    return [result['title'] for result in results]


def test_finds_every_kind_by_word_and_says_where_it_leads(search):
    School.objects.create(name='Hilltop College', slug='hilltop', location='Mbale')
    product = ProductFactory(title='Hilltop blazer')
    club = ClubFactory(name='Hilltop Chess')
    coach = CoachFactory(user=UserFactory(first_name='Hilltop', last_name='Okello'))
    Scholarship.objects.create(title='Hilltop award', provider='Trust', amount=1, eligibility='All', description='x',
                               deadline=datetime.date(2030, 1, 1))
    index.sync_all()
    found = {result['kind']: result for result in search('hilltop')}
    assert set(found) == {'school', 'product', 'club', 'coach', 'scholarship'}
    assert found['school']['link'] == '/school/hilltop'
    assert found['product']['link'] == f'/edushop/product/{product.slug}'
    assert found['product']['detail'] == 'UGX 10,000'
    assert found['club']['link'] == f'/club/{club.pk}?type={club.type}'
    assert found['coach'] == {'kind': 'coach', 'id': coach.pk, 'module': 'educoach', 'title': 'Hilltop Okello',
                              'detail': coach.title, 'link': '/educoach?q=Hilltop%20Okello'}


def test_every_word_must_match_and_the_start_of_a_word_is_enough(search):
    ProductFactory(title='Mathematics Pupil Book P.7')
    ProductFactory(title='Mathematics Pupil Book P.6')
    index.sync_all()
    assert titles(search('math p7')) == ['Mathematics Pupil Book P.7']


def test_title_matches_come_first(search):
    ProductFactory(title='Desk lamp', description='Good beside an atlas')
    ProductFactory(title='Atlas of Africa')
    index.sync_all()
    assert titles(search('atlas')) == ['Atlas of Africa', 'Desk lamp']


@pytest.mark.parametrize('words', ['kalamu', 'ekkalaamu', 'pens'])
def test_swahili_and_luganda_words(search, words):
    ProductFactory(title='Blue pens')
    index.sync_all()
    assert titles(search(words)) == ['Blue pens']


def test_joining_words_are_ignored_and_english_is_left_alone():
    assert in_english('omusomesa w’okubala') == 'teacher coach mathematics'
    assert in_english('Help with Fractions') == 'Help with Fractions'


@pytest.mark.parametrize('text', ['', '   ', "'; --", ':* & | !', '\x00', 'a' * 5000])
def test_odd_searches_are_harmless(search, text):
    assert search(text) == []


def test_hidden_things_are_never_found(search):
    ProductFactory(title='Secret globe', is_active=False)
    ProductFactory(title='Closed globe', category=CategoryFactory(is_active=False))
    index.sync_all()
    assert search('globe') == []


def test_club_notes_lead_to_the_club_without_showing_what_members_pay_for(search):
    club = ClubFactory(name='Science Stars')
    Note.objects.create(club=club, header='Photosynthesis explained', content='The members only answer is chlorophyll')
    index.sync_all()
    results = search('photosynthesis')
    assert titles(results) == ['Science Stars']
    assert 'explained' not in str(results)
    assert search('chlorophyll') == []


def test_follows_changes(search, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        product = ProductFactory(title='Red ruler')
    assert titles(search('ruler')) == ['Red ruler']
    with django_capture_on_commit_callbacks(execute=True):
        product.title = 'Red compass'
        product.save()
    assert search('ruler') == [] and titles(search('compass')) == ['Red compass']
    with django_capture_on_commit_callbacks(execute=True):
        product.category.is_active = False
        product.category.save()
    assert search('compass') == []
    with django_capture_on_commit_callbacks(execute=True):
        product.category.is_active = True
        product.category.save()
        product.delete()
    assert not SearchEntry.objects.exists()


def test_a_coach_who_changes_name_is_found_by_the_new_one(search, django_capture_on_commit_callbacks):
    coach = CoachFactory()
    with django_capture_on_commit_callbacks(execute=True):
        coach.user.first_name, coach.user.last_name = 'Nakato', 'Ruth'
        coach.user.save()
    assert titles(search('nakato')) == ['Nakato Ruth']


def test_a_search_problem_never_blocks_saving(monkeypatch, django_capture_on_commit_callbacks):
    def broken(kind, object_id):
        raise RuntimeError('no')
    monkeypatch.setattr(index, 'sync', broken)
    with django_capture_on_commit_callbacks(execute=True):
        assert ProductFactory().pk


def test_finds_by_meaning_when_no_word_matches(search, by_meaning):
    club = ClubFactory(name='Number Club')
    Note.objects.create(club=club, header='Fractions', content='x')
    ProductFactory(title='Lab coat')
    index.sync_all()
    assert index.fill_vectors() == SearchEntry.objects.count()
    assert titles(search('divide a cake')) == ['Number Club']
    assert search('car insurance please') != titles(search('divide a cake'))


def test_only_new_or_changed_entries_are_read_again(by_meaning):
    product = ProductFactory(title='White shirt')
    ProductFactory(title='Lab coat')
    index.sync_all()
    assert index.fill_vectors() == 2
    assert index.fill_vectors() == 0
    product.price = 1
    product.save()
    index.sync_all()
    assert index.fill_vectors() == 0
    product.title = 'Blue shirt'
    product.save()
    index.sync_all()
    assert index.fill_vectors() == 1


def test_words_still_work_without_the_language_model(search):
    ProductFactory(title='White shirt')
    index.sync_all()
    assert index.fill_vectors() == 0  # switched off in the test settings
    assert titles(search('shirt')) == ['White shirt']


def test_words_still_work_without_pgvector(search, by_meaning, monkeypatch):
    monkeypatch.setattr(index, 'has_vectors', lambda: False)
    ProductFactory(title='White shirt')
    index.sync_all()
    assert index.fill_vectors() == 0
    assert titles(search('shirt')) == ['White shirt']


def test_a_wrong_model_file_is_refused(settings, tmp_path, _http_mock):
    settings.SEARCH_MODEL_DIR = tmp_path
    _http_mock.get(meaning.FILES['model.onnx'][0], body=b'something else')
    with pytest.raises(ValueError):
        meaning._fetch('model.onnx')
    assert list(tmp_path.iterdir()) == []


def test_too_many_searches_are_slowed_down(api_client, monkeypatch):
    from search.views import SearchThrottle
    monkeypatch.setattr(SearchThrottle, 'rate', '2/min')
    assert [api_client.get('/api/v1/search/', {'q': 'x'}).status_code for _ in range(3)] == [200, 200, 429]
