"""What each person can open in a club, through both APIs. Paid content must never reach anyone else."""
import datetime
import json

import pytest
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from educlubs.club_models import (Choice, Club, ClubSubscription, DiscussionMessage, Note, PracticalProject, Question,
                                  RoleModel)
from educlubs.models import Assessment, Lesson, Level, Section, Subject, Subtopic, Topic
from tests.factories import ClubFactory, UserFactory

pytestmark = pytest.mark.django_db

SECRETS = ['LESSON-TITLE', 'LESSON-TEXT', 'QUIZ-ANSWER', 'NOTE-TITLE', 'NOTE-TEXT', 'ROLE-MODEL', 'PROJECT', 'CHAT']
CLUBS = '/api/v1/clubs/'
EVERYTHING = '''query($id: ID!) { clubDetail(id: $id) { name isSubscribed curriculum notes { header content }
  roleModels { name } practical { title } discussion { comment user { username role } } level { name } } }'''


@pytest.fixture
def auth_client(user):
    # A real token, because GraphQL does not see the test client's force_authenticate
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f'Bearer {RefreshToken.for_user(user).access_token}')
    client.user = user
    return client


@pytest.fixture
def club():
    level = Level.objects.create(name='P.5', section=Section.objects.create(name='Test section'))
    subject = Subject.objects.create(name='Maths', level=level)
    club = ClubFactory(name='Maths Club', level=level, subject=subject)
    topic = Topic.objects.create(title='Fractions', subject=subject)
    lesson = Lesson.objects.create(title='LESSON-TITLE', content='LESSON-TEXT', is_published=True,
                                   subtopic=Subtopic.objects.create(title='Halves', topic=topic))
    question = Question.objects.create(text='Half of 4?', assessment=Assessment.objects.create(title='Quiz', lesson=lesson))
    Choice.objects.create(question=question, text='QUIZ-ANSWER', is_correct=True)
    Note.objects.create(club=club, header='NOTE-TITLE', content='NOTE-TEXT')
    RoleModel.objects.create(club=club, name='ROLE-MODEL', contribution='x')
    PracticalProject.objects.create(club=club, title='PROJECT', description='x', steps=[])
    DiscussionMessage.objects.create(club=club, user=UserFactory(), comment='CHAT')
    return club


def join(user, club, days=30, status='active'):
    ends = timezone.now() + datetime.timedelta(days=days)
    return ClubSubscription.objects.create(user=user, club=club, status=status, expires_at=ends)


def graphql(client, query, **variables):
    return client.post('/graphql/', {'query': query, 'variables': variables}, format='json').json()


def everything_seen(client, club):
    """All that this person can get hold of, as one text."""
    pages = [graphql(client, EVERYTHING, id=club.pk)]
    for path in [f'clubs/{club.pk}/', 'clubs/', 'lessons/', 'assessments/', 'discussions/', 'topics/', 'subtopics/',
                 *(f'subtopics/{item.pk}/' for item in Subtopic.objects.all()),
                 *(f'topics/{item.pk}/' for item in Topic.objects.all()),
                 *(f'subjects/{item.pk}/' for item in Subject.objects.all()),
                 *(f'lessons/{item.pk}/' for item in Lesson.objects.all()),
                 *(f'assessments/{item.pk}/' for item in Assessment.objects.all()),
                 *(f'discussions/{item.pk}/' for item in DiscussionMessage.objects.all()),
                 f'clubs/{club.pk}/learning/', f'clubs/{club.pk}/practice/',
                 *(f'clubs/{club.pk}/lessons/{item.pk}/' for item in Lesson.objects.all()),
                 *(f'clubs/{club.pk}/topics/{item.pk}/help/' for item in Topic.objects.all())]:
        pages.append(client.get(CLUBS + path).json())
    return json.dumps(pages)


def test_strangers_see_topic_titles_only(api_client, club):
    seen = everything_seen(api_client, club)
    assert [secret for secret in SECRETS if secret in seen] == []
    topic = Topic.objects.get()
    assert graphql(api_client, EVERYTHING, id=club.pk)['data']['clubDetail']['curriculum'] == [
        {'id': topic.pk, 'title': 'Fractions', 'lessons': []}]


@pytest.mark.parametrize('membership', [None, {'days': -1}, {'status': 'pending'}, {'status': 'cancelled'}])
def test_accounts_without_a_current_membership_see_no_more_than_strangers(auth_client, club, membership):
    if membership:
        join(auth_client.user, club, **membership)
    seen = everything_seen(auth_client, club)
    assert [secret for secret in SECRETS if secret in seen] == []


def test_members_of_another_club_see_nothing_of_this_one(auth_client, club):
    level = Level.objects.create(name='S.1', section=club.level.section)
    other = ClubFactory(name='Other', level=level, subject=Subject.objects.create(name='Art', level=level))
    join(auth_client.user, other)
    seen = everything_seen(auth_client, club)
    assert [secret for secret in SECRETS if secret in seen] == []


def test_members_get_everything_in_both_apis(auth_client, club):
    join(auth_client.user, club)
    data = graphql(auth_client, EVERYTHING, id=club.pk)['data']['clubDetail']
    assert data['isSubscribed'] is True
    listed = [secret for secret in SECRETS if secret not in ('LESSON-TEXT', 'QUIZ-ANSWER')]  # these come with each lesson
    assert [secret for secret in listed if secret not in json.dumps(data)] == []
    rest = auth_client.get(f'{CLUBS}clubs/{club.pk}/').json()
    assert [secret for secret in listed if secret not in json.dumps(rest)] == []
    assert rest['curriculum'] == data['curriculum']
    assert auth_client.get(CLUBS + 'lessons/').json()[0]['content'] == 'LESSON-TEXT'
    assert 'is_correct' not in str(everything_seen(auth_client, club))


def test_staff_can_still_read_every_lesson(club):
    client = APIClient()
    client.force_authenticate(UserFactory(is_staff=True))
    assert len(client.get(CLUBS + 'lessons/').json()) == 1


@pytest.mark.parametrize('query', [
    '{ allClubs { discussion { user { email } } } }',
    '{ allClubs { level { subjects { topics { title } } } } }',
    '{ allClubs { subject { topics { subtopics { lessons { content } } } } } }',
])
def test_graphql_offers_no_way_round(auth_client, club, query):
    join(auth_client.user, club)
    assert 'Cannot query field' in json.dumps(graphql(auth_client, query))


def test_only_members_can_post_and_under_their_own_name(auth_client, club):
    post = 'mutation($club: ID!) { postDiscussionMessage(clubId: $club, comment: "Hello") { message { user { username } } } }'
    assert 'must pay and join' in json.dumps(graphql(auth_client, post, club=club.pk))
    assert auth_client.post(CLUBS + 'discussions/', {'club': club.pk, 'message': 'Hi'}).status_code == 403
    join(auth_client.user, club)
    reply = graphql(auth_client, post, club=club.pk)
    assert reply['data']['postDiscussionMessage']['message']['user']['username'] == auth_client.user.username
    assert auth_client.post(CLUBS + 'discussions/', {'club': club.pk, 'message': 'Hi'}).status_code == 201


def test_a_large_club_opens_with_few_queries(auth_client, club, django_assert_max_num_queries):
    join(auth_client.user, club)
    topic = Topic.objects.get()
    for n in range(12):
        subtopic = Subtopic.objects.create(title=f'Part {n}', topic=topic, order=n)
        for m in range(5):
            lesson = Lesson.objects.create(title=f'{n}.{m}', content='x', subtopic=subtopic, order=m)
            Assessment.objects.create(title='Quiz', lesson=lesson)
    with django_assert_max_num_queries(20):
        data = auth_client.get(f'{CLUBS}clubs/{club.pk}/').json()
    assert len(data['curriculum'][0]['lessons']) == 61


def test_project_steps_arrive_as_a_list(auth_client, club):
    join(auth_client.user, club)
    PracticalProject.objects.filter(club=club).update(steps=['Fold it.', 'Cut it.'])
    data = graphql(auth_client, 'query($id: ID!) { clubDetail(id: $id) { practical { steps } } }', id=club.pk)
    assert data['data']['clubDetail']['practical']['steps'] == ['Fold it.', 'Cut it.']
