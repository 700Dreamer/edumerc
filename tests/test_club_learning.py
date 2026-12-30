"""The learning loop: read, check understanding, and get help when it does not land."""
import datetime

import pytest
from django.utils import timezone

from educlubs.club_models import Choice, ClubSubscription, Question
from educlubs.learning import coaches_for
from educlubs.learning_models import LessonProgress, QuizAttempt
from educlubs.models import Assessment, Lesson, Level, Section, Subject, Subtopic, Topic
from edushop.models import ClubProduct
from tests.factories import ClubFactory, CoachFactory, ProductFactory, UserFactory

pytestmark = pytest.mark.django_db


def add_lesson(topic, title, questions=0, order=0, answers=('Yes', 'No')):
    subtopic, _ = Subtopic.objects.get_or_create(title='Part', topic=topic)
    lesson = Lesson.objects.create(title=title, content=f'{title} text', subtopic=subtopic, order=order, is_published=True)
    if questions:
        assessment = Assessment.objects.create(title='Quiz', lesson=lesson)
        for n in range(questions):
            question = Question.objects.create(assessment=assessment, text=f'{title} question {n}', order=n)
            Choice.objects.create(question=question, text=answers[0], is_correct=True)
            Choice.objects.create(question=question, text=answers[1])
    return lesson


@pytest.fixture
def subject():
    level = Level.objects.create(name='P.5', section=Section.objects.create(name='Lower'))
    return Subject.objects.create(name='Mathematics', level=level)


@pytest.fixture
def topic(subject):
    return Topic.objects.create(title='Fractions', subject=subject, order=1)


@pytest.fixture
def club(subject, auth_client):
    club = ClubFactory(name='Maths Club', level=subject.level, subject=subject)
    ClubSubscription.objects.create(user=auth_client.user, club=club, status='active',
                                    expires_at=timezone.now() + datetime.timedelta(days=30))
    return club


@pytest.fixture
def api(auth_client, club):
    class Api:
        base = f'/api/v1/clubs/clubs/{club.pk}/'

        def get(self, path):
            return auth_client.get(self.base + path)

        def post(self, path, **data):
            return auth_client.post(self.base + path, data, format='json')

        def answer(self, lesson, right):
            """Answer the quiz with this many right answers."""
            questions = list(Question.objects.filter(assessment__lesson=lesson))
            picked = {str(q.pk): q.choices.get(is_correct=n < right).pk for n, q in enumerate(questions)}
            return self.post(f'lessons/{lesson.pk}/quiz/', answers=picked).json()

        def topic(self):
            return self.get('learning/').json()['curriculum'][0]
    return Api()


def test_lessons_arrive_one_at_a_time_and_without_answers(api, topic):
    lesson = add_lesson(topic, 'Halves', questions=2)
    listed = api.topic()['lessons'][0]
    assert listed['state'] == 'new' and listed['questions'] == 2 and 'content' not in listed
    opened = api.get(f'lessons/{lesson.pk}/').json()
    assert opened['content'] == 'Halves text' and len(opened['questions']) == 2
    assert 'is_correct' not in str(opened)
    assert api.topic()['lessons'][0]['state'] == 'started'


def test_a_lesson_with_a_quiz_is_done_only_when_it_is_passed(api, topic):
    lesson = add_lesson(topic, 'Halves', questions=3)
    api.post('learning/', read=[lesson.pk])
    assert api.topic()['lessons'][0]['state'] == 'new'
    result = api.answer(lesson, right=2)  # 67%, just short of 70%
    assert (result['score'], result['total'], result['passed']) == (2, 3, False)
    assert api.topic()['lessons'][0]['state'] == 'again'
    assert api.answer(lesson, right=3)['passed'] is True
    assert api.topic()['state'] == 'understood'


def test_right_answers_are_kept_back_until_the_quiz_is_passed(api, topic):
    lesson = add_lesson(topic, 'Halves', questions=3)
    failed = api.answer(lesson, right=1)
    assert len(failed['wrong']) == 2 and failed['right_answers'] == {}
    assert len(api.answer(lesson, right=3)['right_answers']) == 3


def test_a_pass_is_never_taken_away(api, topic):
    lesson = add_lesson(topic, 'Halves', questions=1)
    api.answer(lesson, right=1)
    for _ in range(3):
        assert api.answer(lesson, right=0)['help'] is None
    assert api.topic()['lessons'][0]['state'] == 'done'


def test_help_comes_after_the_second_failed_quiz(api, club, topic):
    coach = CoachFactory(user=UserFactory(first_name='Ruth', last_name='Nakato'), subjects=['Maths'], levels=['P.5'])
    CoachFactory(subjects=['English'])
    book = ProductFactory(title='Fractions workbook')
    ClubProduct.objects.create(club=club, product=book, role=ClubProduct.RECOMMENDED)
    lesson = add_lesson(topic, 'Halves', questions=2)
    assert api.answer(lesson, right=0)['help'] is None
    offered = api.answer(lesson, right=0)['help']
    assert offered['topic']['title'] == 'Fractions'
    assert [(c['id'], c['name'], c['rating']) for c in offered['coaches']] == [(coach.pk, 'Ruth Nakato', None)]
    assert [p['title'] for p in offered['products']] == ['Fractions workbook']
    overview = api.get('learning/').json()
    assert overview['needs_help'] == [{'id': topic.pk, 'title': 'Fractions'}] and overview['curriculum'][0]['state'] == 'help'
    assert api.get(f'topics/{topic.pk}/help/').json()['coaches'][0]['name'] == 'Ruth Nakato'
    api.answer(lesson, right=2)
    assert api.get('learning/').json()['needs_help'] == []


def test_coaches_for_the_same_class_and_better_rated_come_first(club, user):
    other_class = CoachFactory(subjects=['Mathematics'], levels=['S.4'], rating=5, review_count=9)
    rated = CoachFactory(subjects=['Mathematics'], levels=['P5'], rating=4, review_count=3)
    unrated = CoachFactory(subjects=['MATHS'], levels=['P.5'], rating=5, review_count=0)
    CoachFactory(user=user, subjects=['Mathematics'], levels=['P.5'])  # never yourself
    assert coaches_for(club, user) == [rated, unrated, other_class]


@pytest.mark.parametrize('answers', [
    ('The correct core definition of this topic.', 'An unrelated concept.'),
    ('The verified core principle of this topic.', 'An incorrect alternative statement.'),
    ('True statement matching syllabus guidelines.', 'False statement.'),
])
def test_placeholder_quizzes_are_never_asked(api, topic, answers):
    lesson = add_lesson(topic, 'Halves', questions=1, answers=answers)
    assert api.get(f'lessons/{lesson.pk}/').json()['questions'] == []
    assert api.get('practice/').json()['questions'] == []
    assert api.post(f'lessons/{lesson.pk}/quiz/', answers={}).status_code == 400
    # Such a lesson is finished by reading it, and the topic is only called read
    api.post('learning/', read=[lesson.pk])
    assert api.topic()['state'] == 'read'
    api.post('learning/', unread=[lesson.pk])
    assert api.topic()['state'] == 'started'


def test_the_summary_says_what_is_next(api, topic):
    first, second = add_lesson(topic, 'One', order=1), add_lesson(topic, 'Two', order=2)
    assert api.get('learning/').json()['next']['id'] == first.pk
    overview = api.post('learning/', read=[first.pk]).json()
    assert (overview['done'], overview['total'], overview['next']['id']) == (1, 2, second.pk)
    assert api.post('learning/', read=[second.pk]).json()['next'] is None


def test_practice_marks_what_was_asked_and_points_to_weak_topics(api, topic, subject):
    strong = add_lesson(topic, 'Halves', questions=2)
    weak = add_lesson(Topic.objects.create(title='Decimals', subject=subject, order=2), 'Tenths', questions=2)
    assert api.get('practice/').json()['questions'] == []  # nothing is finished yet
    api.answer(strong, right=2)
    assert api.get('learning/').json()['practice_questions'] == 2
    api.answer(weak, right=2)
    asked = api.get('practice/?size=20').json()['questions']
    assert len(asked) == 4 and 'is_correct' not in str(asked) and {q['topic'] for q in asked} == {'Fractions', 'Decimals'}
    answers = {str(q.pk): q.choices.get(is_correct=True).pk for q in Question.objects.filter(assessment__lesson=strong)}
    result = api.post('practice/', questions=[q['id'] for q in asked], answers=answers).json()
    assert (result['score'], result['total'], result['passed']) == (2, 4, False)
    assert [(t['title'], t['score']) for t in result['topics']] == [('Decimals', 0), ('Fractions', 2)]
    # A practice test never counts for or against a lesson
    assert QuizAttempt.objects.filter(lesson=weak).count() == 1
    assert api.get('learning/').json()['done'] == 2


@pytest.mark.parametrize('data', [{}, {'answers': []}, {'answers': 'x'}])
def test_odd_quiz_answers_are_refused(api, topic, data):
    assert api.post(f'lessons/{add_lesson(topic, "Halves", questions=1).pk}/quiz/', **data).status_code == 400


def test_a_choice_from_another_question_is_wrong(api, topic):
    lesson = add_lesson(topic, 'Halves', questions=2)
    one, two = Question.objects.all()
    result = api.post(f'lessons/{lesson.pk}/quiz/', answers={str(one.pk): two.choices.get(is_correct=True).pk}).json()
    assert result['score'] == 0 and len(result['wrong']) == 2


def test_lessons_of_other_clubs_stay_shut(api, subject):
    other = Subject.objects.create(name='Art', level=subject.level)
    lesson = add_lesson(Topic.objects.create(title='Colour', subject=other), 'Red', questions=1)
    assert api.get(f'lessons/{lesson.pk}/').status_code == 404
    assert api.post(f'lessons/{lesson.pk}/quiz/', answers={}).status_code == 404
    api.post('learning/', read=[lesson.pk])
    assert not LessonProgress.objects.exists()


def test_everyone_has_their_own_progress(api, club, topic):
    lesson = add_lesson(topic, 'Halves')
    LessonProgress.objects.create(user=UserFactory(), lesson=lesson, finished_at=timezone.now())
    assert api.get('learning/').json()['done'] == 0


@pytest.mark.parametrize('path', ['learning/', 'practice/'])
def test_members_only(api, club, path):
    ClubSubscription.objects.update(expires_at=timezone.now())
    assert api.get(path).status_code == 403


def test_staff_can_write_questions_in_admin(client, staff_user, topic):
    add_lesson(topic, 'Halves', questions=1)
    client.force_login(staff_user)
    for page in ('assessment', 'question', 'quizattempt'):
        assert client.get(f'/admin/educlubs/{page}/').status_code == 200
    assert client.get(f'/admin/educlubs/question/{Question.objects.get().pk}/change/').status_code == 200
