"""Lessons open in order, hold any mix of pieces, and show the shop products they use."""
import pytest
from django.core.exceptions import ValidationError

from educlubs import learning
from educlubs.learning_models import LessonProgress
from educlubs.models import Topic
from educlubs.piece_models import LessonPiece
from edushop.models import ClubProduct, LessonProduct
from tests.factories import ProductFactory
from tests.test_club_learning import add_lesson, api, club, subject, topic  # noqa: F401 (fixtures)

pytestmark = pytest.mark.django_db


def states(api):  # noqa: F811
    return [lesson['state'] for topic in api.get('learning/').json()['curriculum'] for lesson in topic['lessons']]


def test_the_next_lesson_opens_when_this_one_is_understood(api, topic, subject):  # noqa: F811
    first = add_lesson(topic, 'One', questions=2, order=1)
    second = add_lesson(topic, 'Two', order=2)
    third = add_lesson(Topic.objects.create(title='Decimals', subject=subject, order=2), 'Three', questions=1)
    assert states(api) == ['new', 'locked', 'locked']
    for lesson in (second, third):
        assert api.get(f'lessons/{lesson.pk}/').status_code == 403
        assert api.post(f'lessons/{lesson.pk}/quiz/', answers={}).status_code == 403
    api.post('learning/', read=[second.pk])
    assert not LessonProgress.objects.exists()

    api.answer(first, right=1)
    assert states(api) == ['again', 'locked', 'locked']
    api.answer(first, right=2)
    assert states(api) == ['done', 'new', 'locked']
    api.post('learning/', read=[second.pk])
    assert states(api) == ['done', 'done', 'new']
    assert api.get(f'lessons/{third.pk}/').status_code == 200


def test_finished_lessons_stay_open_when_one_is_added_before_them(api, topic):  # noqa: F811
    lesson = add_lesson(topic, 'Two', order=2)
    api.post('learning/', read=[lesson.pk])
    add_lesson(topic, 'One', order=1)
    assert states(api) == ['new', 'done']
    assert api.get(f'lessons/{lesson.pk}/').status_code == 200


def test_several_lessons_can_be_marked_at_once_but_not_past_a_quiz(api, topic):  # noqa: F811
    lessons = [add_lesson(topic, str(n), order=n, questions=n == 3) for n in (1, 2, 3, 4)]
    api.post('learning/', read=[lesson.pk for lesson in reversed(lessons)])
    assert states(api) == ['done', 'done', 'new', 'locked']


def test_the_order_can_be_switched_off(api, topic, monkeypatch):  # noqa: F811
    add_lesson(topic, 'One', order=1)
    second = add_lesson(topic, 'Two', order=2)
    monkeypatch.setattr(learning, 'LESSONS_IN_ORDER', False)
    assert states(api) == ['new', 'new'] and api.get(f'lessons/{second.pk}/').status_code == 200


def test_pieces_come_in_order_and_questions_without_their_answer(api, topic):  # noqa: F811
    lesson = add_lesson(topic, 'Halves')
    asks = LessonPiece.objects.create(lesson=lesson, kind='question', text='Half of 8?', lines='2\n*4\n6', order=2)
    LessonPiece.objects.create(lesson=lesson, kind='picture', text='A cut orange', image='lessons/orange.png', order=1)
    LessonPiece.objects.create(lesson=lesson, kind='activity', lines='Fold it.\n\nCut it.', order=3)
    look, question, activity = api.get(f'lessons/{lesson.pk}/').json()['pieces']
    assert look['image'].startswith('http') and look['image'].endswith('lessons/orange.png')
    assert sorted(choice['text'] for choice in question['choices']) == ['2', '4', '6'] and '*' not in str(question)
    assert activity['steps'] == ['Fold it.', 'Cut it.']

    def answer(**data):
        return api.post(f'lessons/{lesson.pk}/try/', **data)
    marked = {c['text']: answer(piece=asks.pk, choice=c['id']).json()['correct'] for c in question['choices']}
    assert marked == {'2': False, '4': True, '6': False}
    for odd in ({}, {'piece': asks.pk, 'choice': 9}, {'piece': asks.pk, 'choice': -1}, {'piece': look['id'], 'choice': 0}, {'piece': 'x', 'choice': 0}):
        assert answer(**odd).status_code == 400
    assert api.get('learning/').json()['done'] == 0


@pytest.mark.parametrize('data', [
    {'kind': 'picture', 'text': 'No picture'}, {'kind': 'activity'}, {'kind': 'text'}, {'kind': 'video'},
    {'kind': 'question', 'text': 'None right?', 'lines': '1\n2'}, {'kind': 'question', 'text': 'Two right?', 'lines': '*1\n*2'},
])
def test_unfinished_pieces_are_refused_in_admin(data):
    with pytest.raises(ValidationError):
        LessonPiece(**data).clean()


def test_a_lesson_shows_what_it_uses_and_help_offers_it_first(api, club, topic):  # noqa: F811
    lesson = add_lesson(topic, 'Halves', questions=1)
    ClubProduct.objects.create(club=club, product=ProductFactory(title='Workbook'), role=ClubProduct.RECOMMENDED)
    LessonProduct.objects.create(lesson=lesson, product=ProductFactory(title='Counters'), note='To share out', instead='Bottle tops')
    LessonProduct.objects.create(lesson=lesson, product=ProductFactory(title='Gone', is_active=False))
    things = api.get(f'lessons/{lesson.pk}/').json()['things']
    assert [(t['product']['title'], t['note'], t['instead']) for t in things] == [('Counters', 'To share out', 'Bottle tops')]
    offered = api.get(f'topics/{topic.pk}/help/').json()['products']
    assert [product['title'] for product in offered] == ['Counters', 'Workbook']


def test_staff_can_add_pieces_and_products_to_a_lesson(client, staff_user, topic):  # noqa: F811
    client.force_login(staff_user)
    page = client.get(f'/admin/educlubs/lesson/{add_lesson(topic, "Halves").pk}/change/')
    assert page.status_code == 200 and b'You will need' in page.content and b'Pieces' in page.content
