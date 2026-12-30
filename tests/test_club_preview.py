"""What visitors may try before joining a club, and nothing more."""
import json

import pytest

from educlubs import learning
from educlubs.club_models import Choice, Note, PracticalProject, Question, RoleModel
from educlubs.models import Assessment, Lesson, Level, Section, Subject, Subtopic, Topic
from tests.factories import ClubFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def club():
    level = Level.objects.create(name='P.5', section=Section.objects.create(name='Test section'))
    subject = Subject.objects.create(name='Maths', level=level)
    club = ClubFactory(name='Maths Club', level=level, subject=subject)
    part = Subtopic.objects.create(title='Halves', topic=Topic.objects.create(title='Fractions', subject=subject))
    for order, name in enumerate(('DRAFT', 'FIRST', 'SECOND')):
        lesson = Lesson.objects.create(title=name, content=f'{name}-TEXT', subtopic=part, order=order, is_published=name != 'DRAFT')
        question = Question.objects.create(text=f'{name}-ASKS', assessment=Assessment.objects.create(title='Quiz', lesson=lesson))
        Choice.objects.create(question=question, text='yes', is_correct=True)
        Choice.objects.create(question=question, text='no')
    Note.objects.create(club=club, header='NOTE-TITLE', content='NOTE-TEXT')
    RoleModel.objects.create(club=club, name='ROLE-MODEL', contribution='x')
    PracticalProject.objects.create(club=club, title='Build', description='x', steps=['one', 'two', 'STEP-THREE'])
    return club


def url(club):
    return f'/api/v1/clubs/clubs/{club.pk}/preview/'


def test_visitors_get_the_first_published_lesson_and_no_other(api_client, club):
    data = api_client.get(url(club)).json()
    assert data['free_lesson']['content'] == 'FIRST-TEXT'
    assert [lesson['title'] for lesson in data['curriculum'][0]['lessons']] == ['FIRST', 'SECOND']
    assert [question['text'] for question in data['questions']] == ['FIRST-ASKS']
    assert data['project'] == {'title': 'Build', 'steps': ['one', 'two'], 'more': 1}
    text = json.dumps(data)
    for hidden in ('DRAFT', 'SECOND-TEXT', 'SECOND-ASKS', 'NOTE-T', 'ROLE-MODEL', 'STEP-THREE', 'is_correct'):
        assert hidden not in text


def test_only_the_free_question_is_marked(api_client, club):
    def answer(name, choice):
        chosen = Choice.objects.get(question__text=f'{name}-ASKS', text=choice)
        return api_client.post(url(club), {'question': chosen.question_id, 'choice': chosen.pk}, format='json')
    assert answer('FIRST', 'yes').json() == {'correct': True}
    assert answer('FIRST', 'no').json() == {'correct': False}
    assert answer('SECOND', 'yes').status_code == 400
    assert api_client.post(url(club), {'question': 'x', 'choice': None}, format='json').status_code == 400


def test_the_free_lesson_can_be_closed(api_client, club, monkeypatch):
    monkeypatch.setattr(learning, 'FREE_LESSON', False)
    data = api_client.get(url(club)).json()
    assert data['free_lesson'] is None and data['questions'] == []


def test_an_empty_club_has_a_preview(api_client):
    level = Level.objects.create(name='P.6', section=Section.objects.create(name='Test section'))
    data = api_client.get(url(ClubFactory(level=level))).json()
    assert (data['curriculum'], data['free_lesson'], data['questions'], data['project']) == ([], None, [], None)
