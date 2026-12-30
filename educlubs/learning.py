"""
The learning loop of a club: read a lesson, check it was understood, and get help when it was not.

- A lesson with a quiz is done when the quiz is passed. A lesson without one is done when the learner says so.
- After the first failed quiz the learner is sent back to the lesson. After HELP_AFTER failed quizzes the
  topic needs help: coaches who teach the subject and shop products for it are suggested.
"""
import random
import re

from django.db import transaction
from django.utils import timezone

from .access import club_subject, is_member
from .learning_models import LessonProgress, QuizAnswer, QuizAttempt
from .models import Lesson

PASS_PERCENT = 70
HELP_AFTER = 2
PRACTICE_SIZES = (10, 20)

# The answers our import scripts fill in until somebody writes a real quiz. They give themselves away,
# so a question that uses them says nothing about what the learner understood and is never asked.
PLACEHOLDER_ANSWERS = {
    'the correct core definition of this topic', 'an unrelated concept', 'a completely wrong alternative',
    'true statement matching syllabus guidelines', 'false statement',
    'the verified core principle of this topic', 'an incorrect alternative statement',
}


def is_real(question):
    """Whether a question can check understanding: two or more answers, a right one, and none made up."""
    choices = list(question.choices.all())
    return (len(choices) > 1 and any(choice.is_correct for choice in choices)
            and not any(choice.text.strip().rstrip('.').lower() in PLACEHOLDER_ANSWERS for choice in choices))


def questions_of(lesson):
    return [question for assessment in lesson.assessments.all()
            for question in sorted(assessment.questions.all(), key=lambda item: (item.order, item.pk)) if is_real(question)]


def shown(question, **extra):
    """A question as the learner gets it: never with the right answer, and in an order that doesn't give it away."""
    choices = sorted(question.choices.all(), key=lambda choice: choice.pk)
    random.Random(question.pk).shuffle(choices)
    return {'id': question.pk, 'text': question.text,
            'choices': [{'id': choice.pk, 'text': choice.text} for choice in choices], **extra}


def _topics(club):
    subject = club_subject(club)
    if not subject:
        return []
    return subject.topics.order_by('order', 'title').prefetch_related('subtopics__lessons__assessments__questions__choices')


def _lessons(topic):
    return [lesson for subtopic in topic.subtopics.all() for lesson in subtopic.lessons.all()]


def curriculum(club, user):
    """
    The club's topics in order. Members also get the lessons, without their text, and how far they
    are with each; others only see the topic titles.
    """
    subject = club_subject(club)
    if not subject:
        return []
    if not is_member(club, user):
        titles = subject.topics.order_by('order', 'title').values_list('id', 'title')
        return [{'id': pk, 'title': title, 'lessons': []} for pk, title in titles]

    read = {row.lesson_id: row for row in LessonProgress.objects.filter(
        user=user, lesson__subtopic__topic__subject=subject)}
    tries = {}
    for lesson_id, passed in QuizAttempt.objects.filter(
            user=user, lesson__subtopic__topic__subject=subject).values_list('lesson_id', 'passed'):
        tries.setdefault(lesson_id, []).append(passed)

    found = []
    for topic in _topics(club):
        lessons = []
        for lesson in _lessons(topic):
            count, tried, progress = len(questions_of(lesson)), tries.get(lesson.pk, []), read.get(lesson.pk)
            if count:
                state = 'done' if any(tried) else 'again' if tried else 'started' if progress else 'new'
            else:
                state = 'done' if progress and progress.finished_at else 'started' if progress else 'new'
            lessons.append({
                'id': lesson.pk,
                'title': lesson.title,
                'type': 'Video Lesson' if lesson.video_url else 'Reading Material',
                'duration': f'{lesson.duration_minutes}m' if lesson.duration_minutes else '15m',
                'questions': count,
                'state': state,
                'attempts': len(tried),
            })
        found.append({'id': topic.pk, 'title': topic.title, 'state': _topic_state(lessons), 'lessons': lessons})
    return found


def _topic_state(lessons):
    if any(lesson['state'] == 'again' and lesson['attempts'] >= HELP_AFTER for lesson in lessons):
        return 'help'
    if lessons and all(lesson['state'] == 'done' for lesson in lessons):
        # Only a passed quiz shows it was understood; without one, all we know is that it was read
        return 'understood' if any(lesson['questions'] for lesson in lessons) else 'read'
    return 'new' if all(lesson['state'] == 'new' for lesson in lessons) else 'started'


def overview(club, user):
    """The curriculum with a summary: how much is done, what comes next, and which topics need help."""
    topics = curriculum(club, user)
    lessons = [lesson for topic in topics for lesson in topic['lessons']]
    following = next((lesson for lesson in lessons if lesson['state'] in ('started', 'again')), None) \
        or next((lesson for lesson in lessons if lesson['state'] == 'new'), None)
    return {
        'curriculum': topics,
        'done': sum(lesson['state'] == 'done' for lesson in lessons),
        'total': len(lessons),
        'next': following and {'id': following['id'], 'title': following['title']},
        'needs_help': [{'id': topic['id'], 'title': topic['title']} for topic in topics if topic['state'] == 'help'],
        'practice_questions': sum(lesson['questions'] for lesson in lessons),
    }


def club_lessons(club):
    subject = club_subject(club)
    return Lesson.objects.filter(subtopic__topic__subject=subject) if subject else Lesson.objects.none()


def open_lesson(lesson, user):
    """The whole lesson, and a note that the learner has started it."""
    LessonProgress.objects.get_or_create(user=user, lesson=lesson)
    topic = lesson.subtopic.topic
    return {
        'id': lesson.pk,
        'title': lesson.title,
        'type': 'Video Lesson' if lesson.video_url else 'Reading Material',
        'duration': f'{lesson.duration_minutes}m' if lesson.duration_minutes else '15m',
        'objectives': lesson.objectives or '',
        'content': lesson.content,
        'video_url': lesson.video_url,
        'topic': {'id': topic.pk, 'title': topic.title},
        'questions': [shown(question) for question in questions_of(lesson)],
        'pass_percent': PASS_PERCENT,
    }


def set_read(club, user, lesson_ids, finished=True):
    """Mark lessons as read, or not. Lessons with a quiz are left alone: only passing it completes them."""
    lessons = club_lessons(club).filter(pk__in=lesson_ids).prefetch_related('assessments__questions__choices')
    for lesson in lessons:
        if not questions_of(lesson):
            LessonProgress.objects.update_or_create(
                user=user, lesson=lesson, defaults={'finished_at': timezone.now() if finished else None})


def _mark(user, club, questions, answers, lesson=None):
    """Save an attempt. `answers` is {question id: choice id}; anything missing or odd counts as wrong."""
    rows = []
    for question in questions:
        picked = str(answers.get(str(question.pk), ''))
        choice = next((item for item in question.choices.all() if str(item.pk) == picked), None)
        rows.append(QuizAnswer(question=question, choice=choice, correct=bool(choice and choice.is_correct)))
    score = sum(row.correct for row in rows)
    with transaction.atomic():
        attempt = QuizAttempt.objects.create(user=user, club=club, lesson=lesson, score=score, total=len(rows),
                                             passed=score * 100 >= PASS_PERCENT * len(rows))
        for row in rows:
            row.attempt = attempt
        QuizAnswer.objects.bulk_create(rows)
    return attempt, rows


def _right_answers(questions):
    return {question.pk: next(choice.pk for choice in question.choices.all() if choice.is_correct) for question in questions}


def answer_quiz(club, lesson, user, answers):
    questions = questions_of(lesson)
    if not questions:
        return None
    LessonProgress.objects.get_or_create(user=user, lesson=lesson)
    attempt, rows = _mark(user, club, questions, answers, lesson)
    tries = QuizAttempt.objects.filter(user=user, lesson=lesson)
    stuck = not tries.filter(passed=True).exists() and tries.count() >= HELP_AFTER
    return {
        'score': attempt.score, 'total': attempt.total, 'passed': attempt.passed, 'attempts': tries.count(),
        'wrong': [row.question_id for row in rows if not row.correct],
        # Until it is passed the learner sees which answers were wrong, not what was right
        'right_answers': _right_answers(questions) if attempt.passed else {},
        'help': help_with(club, lesson.subtopic.topic, user) if stuck else None,
    }


def _practice_pool(club):
    return {question.pk: (question, topic, lesson) for topic in _topics(club) for lesson in _lessons(topic)
            for question in questions_of(lesson)}


def practice_test(club, size):
    """Questions from all over the club, as an exam would ask them."""
    pool = list(_practice_pool(club).values())
    picked = random.sample(pool, min(size, len(pool)))
    return [shown(question, topic=topic.title, lesson=lesson.title) for question, topic, lesson in picked]


def answer_practice(club, user, question_ids, answers):
    """Mark a practice test and show which topics to go back to."""
    pool = _practice_pool(club)
    asked = [pool[pk] for pk in dict.fromkeys(question_ids) if pk in pool][:max(PRACTICE_SIZES)]
    if not asked:
        return None
    attempt, rows = _mark(user, club, [question for question, _, _ in asked], answers)
    topics = {}
    for row, (_, topic, _) in zip(rows, asked):
        counted = topics.setdefault(topic.pk, {'id': topic.pk, 'title': topic.title, 'score': 0, 'total': 0})
        counted['total'] += 1
        counted['score'] += row.correct
    return {
        'score': attempt.score, 'total': attempt.total, 'passed': attempt.passed,
        'wrong': [row.question_id for row in rows if not row.correct],
        'right_answers': _right_answers([question for question, _, _ in asked]),
        'topics': sorted(topics.values(), key=lambda item: item['score'] / item['total']),
    }


# ---- Help: the people and things that can carry a learner further ----

SAME_SUBJECT = {'math': 'mathematics', 'maths': 'mathematics', 'sst': 'social', 'bio': 'biology', 'chem': 'chemistry'}
SAYS_LITTLE = {'and', 'of', 'the', 'studies', 'study', 'general', 'integrated', 'education', 'principal', 'subsidiary', 'club'}


def _subject_words(text):
    return {SAME_SUBJECT.get(word, word) for word in re.findall(r'[a-z]+', str(text).lower())} - SAYS_LITTLE


def _level(text):
    return re.sub(r'[^a-z0-9]', '', str(text).lower())


def coaches_for(club, user, limit=3):
    """Coaches who teach the club's subject; those who teach its class come first."""
    from educoach.models import Coach
    subject = club_subject(club)
    wanted = _subject_words(subject.name) if subject else set()
    levels = {_level(club.level.name), _level(club.level.section.name)}
    found = []
    for coach in Coach.objects.filter(user__is_active=True).exclude(user=user).select_related('user'):
        if wanted & _subject_words(' '.join(map(str, coach.subjects or []))):
            teaches_level = bool(levels & {_level(level) for level in coach.levels or []})
            found.append((not teaches_level, -float(coach.rating) if coach.review_count else 0, coach.pk, coach))
    return [coach for *_, coach in sorted(found, key=lambda item: item[:3])[:limit]]


def help_with(club, topic, user):
    """What to offer a learner who is stuck on a topic."""
    from edushop.links import club_products
    from edushop.serializers import ProductSerializer
    products = club_products(club)
    items = [pin.product for pin in products['recommended']] + products['related'] + [pin.product for pin in products['kits']]
    return {
        'topic': {'id': topic.pk, 'title': topic.title},
        'coaches': [{
            'id': coach.pk,
            'name': coach.user.get_full_name() or coach.user.username,
            'title': coach.title,
            'price': coach.price_per_hour,
            'rating': coach.rating if coach.review_count else None,
        } for coach in coaches_for(club, user)],
        'products': ProductSerializer(items[:3], many=True).data,
    }
