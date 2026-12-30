"""Finding clubs: by class, by search, and the learner's own."""
import datetime

import pytest
from django.utils import timezone

from educlubs.club_models import ClubSubscription
from educlubs.models import Level, Section, Subject, Topic
from tests.factories import ClubFactory, UserFactory
from tests.test_club_learning import add_lesson

pytestmark = pytest.mark.django_db
URL = '/api/v1/clubs/clubs/'


@pytest.fixture
def clubs():
    section = Section.objects.create(name='Test section')
    made = {}
    for level_name in ('P.5', 'S.4'):
        level = Level.objects.create(name=level_name, section=section)
        for name in ('Maths', 'Art'):
            subject = Subject.objects.create(name=name, level=level)
            made[f'{name} {level_name}'] = ClubFactory(name=name, level=level, subject=subject, description='')
    return made


def join(user, club, days=30):
    ClubSubscription.objects.create(user=user, club=club, status='active', expires_at=timezone.now() + datetime.timedelta(days=days))


def names(answer):
    return sorted(f"{club['name']} {club['level_name']}" for club in answer.json()['results'])


def test_clubs_of_a_class_and_search_in_every_class(api_client, clubs):
    assert names(api_client.get(URL, {'subcategory_id': clubs['Art P.5'].level_id, 'type': 'subject'})) == ['Art P.5', 'Maths P.5']
    assert names(api_client.get(URL, {'search': 'math'})) == ['Maths P.5', 'Maths S.4']
    assert names(api_client.get(URL, {'search': 'maths s.4'})) == ['Maths S.4']
    assert names(api_client.get(URL, {'search': 'pizza'})) == []


def test_my_clubs_come_with_progress_and_the_last_used_first(auth_client, clubs):
    maths, art = clubs['Maths P.5'], clubs['Art S.4']
    lessons = {club: [add_lesson(Topic.objects.create(title='One', subject=club.subject), title, order=n)
                      for n, title in enumerate(('A',))] for club in (maths, art)}
    second = add_lesson(maths.subject.topics.get(), 'B', order=2)
    join(auth_client.user, maths)
    join(auth_client.user, art)
    join(auth_client.user, clubs['Art P.5'], days=-1)  # ended
    join(UserFactory(), clubs['Maths S.4'])  # somebody else's
    for club in (art, maths):
        assert auth_client.post(f'{URL}{club.pk}/learning/', {'read': [lessons[club][0].pk]}, format='json').status_code == 200
    first, last = auth_client.get(f'{URL}mine/').json()
    assert (first['club']['id'], first['done'], first['total'], first['next']['id']) == (maths.pk, 1, 2, second.pk)
    assert (last['club']['id'], last['next']) == (art.pk, None) and last['club']['is_subscribed']


def test_my_clubs_need_an_account(api_client):
    assert api_client.get(f'{URL}mine/').status_code == 401
