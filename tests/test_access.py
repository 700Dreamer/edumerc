"""Who may change what: accounts, schools, classes, bookings, exam orders and discussions."""
import datetime
from decimal import Decimal

import pytest

from educlubs.models import Club, DiscussionMessage, Level
from educoach.models import Coach, CoachingSession, VirtualClass
from edupedia.models import School, SchoolEvent
from eduquest.models import MaterialOrder
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

REGISTER = '/api/v1/auth/register/'
PROFILE = '/api/v1/auth/profile/update/'
SCHOOLS = '/api/v1/schools/'
CLASSES = '/api/v1/coach/classes/'


def sign_up(client, role):
    return client.post(REGISTER, {'username': 'newbie', 'email': 'newbie@example.com', 'password': 'Str0ng-pass-1', 'role': role})


@pytest.fixture
def school():
    return School.objects.create(name='Hill School', slug='hill-school', location='Kampala')


@pytest.fixture
def coach():
    user = UserFactory(role='TEACHER', is_coach=True)
    return Coach.objects.create(user=user, price_per_hour=Decimal('20000'))


@pytest.fixture
def lesson(coach):
    return VirtualClass.objects.create(coach=coach, title='Algebra', subject='Maths', level='P.7', price=5000,
                                       start_date=datetime.date.today(), schedule='Mondays')


CLASS_DATA = {'title': 'Fractions', 'subject': 'Maths', 'level': 'P.6', 'start_date': '2030-01-01', 'schedule': 'Fridays', 'price': '1000'}


# Accounts

def test_nobody_registers_as_admin(api_client):
    response = sign_up(api_client, 'ADMIN')
    assert response.status_code == 400
    assert 'role' in response.json()


@pytest.mark.parametrize('role', ['STUDENT', 'TEACHER', 'PARENT', 'SCHOOL'])
def test_public_roles_can_register(api_client, role):
    response = sign_up(api_client, role)
    assert response.status_code == 201
    assert response.json()['role'] == role


def test_members_change_role_but_never_to_admin(auth_client):
    assert auth_client.patch(PROFILE, {'role': 'PARENT'}).status_code == 200
    assert auth_client.patch(PROFILE, {'role': 'ADMIN'}).status_code == 400
    auth_client.user.refresh_from_db()
    assert auth_client.user.role == 'PARENT'


def test_an_admin_can_still_save_their_profile(staff_client):
    assert staff_client.patch(PROFILE, {'role': 'ADMIN', 'bio': 'Hello'}).status_code == 200


# Schools

@pytest.mark.parametrize('who', ['api_client', 'auth_client'])
def test_only_staff_change_schools(who, school, request):
    client = request.getfixturevalue(who)
    url = f'{SCHOOLS}{school.slug}/'
    assert client.get(url).status_code == 200
    assert client.post(SCHOOLS, {'name': 'Fake', 'slug': 'fake'}).status_code in (401, 403)
    assert client.patch(url, {'name': 'Changed'}).status_code in (401, 403)
    assert client.delete(url).status_code in (401, 403)
    school.refresh_from_db()
    assert school.name == 'Hill School'


def test_staff_can_change_schools(staff_client, school):
    assert staff_client.patch(f'{SCHOOLS}{school.slug}/', {'name': 'Hilltop'}).status_code == 200


def test_school_events_open_to_read_and_closed_to_change(api_client, auth_client, school):
    event = SchoolEvent.objects.create(school=school, title='Sports day', date='2030-01-01T09:00:00Z')
    assert api_client.get(f'{SCHOOLS}events/').status_code == 200
    assert auth_client.delete(f'{SCHOOLS}events/{event.pk}/').status_code == 403


def test_reviews_need_an_account_and_are_one_each(api_client, auth_client, school):
    url = f'{SCHOOLS}{school.slug}/reviews/'
    review = {'rating': 4, 'comment': 'Friendly teachers.'}
    assert api_client.get(url).status_code == 200
    assert api_client.post(url, review).status_code == 401
    assert auth_client.post(url, review).status_code == 201
    assert auth_client.post(url, review).status_code == 400


# Classes

def test_only_the_coach_or_staff_change_a_class(auth_client, api_client, staff_client, lesson):
    url = f'{CLASSES}{lesson.pk}/'
    for client in (api_client, auth_client):
        assert client.get(url).status_code == 200
        assert client.patch(url, {'price': '1'}).status_code in (401, 403)
        assert client.delete(url).status_code in (401, 403)
    assert staff_client.patch(url, {'title': 'Algebra 1'}).status_code == 200
    api_client.force_authenticate(user=lesson.coach.user)
    assert api_client.patch(url, {'title': 'Algebra 2'}).status_code == 200
    assert api_client.delete(url).status_code == 204


def test_coaches_add_classes_under_their_own_name(auth_client, api_client, coach):
    assert auth_client.post(CLASSES, CLASS_DATA).status_code == 403
    api_client.force_authenticate(user=coach.user)
    assert api_client.post(CLASSES, CLASS_DATA).status_code == 201
    assert VirtualClass.objects.get(title='Fractions').coach == coach


# Bookings and exam orders keep the price that was agreed

def test_a_booking_cannot_be_edited_or_deleted(auth_client, coach):
    session = CoachingSession.objects.create(student=auth_client.user, coach=coach, date=datetime.date(2030, 1, 1),
                                             start_time=datetime.time(9), end_time=datetime.time(10), duration=1, total_price=20000)
    url = f'/api/v1/coach/sessions/{session.pk}/'
    assert auth_client.get(url).status_code == 200
    assert auth_client.patch(url, {'duration': 8}).status_code == 405
    assert auth_client.delete(url).status_code == 405


def test_an_exam_order_cannot_be_repriced_or_deleted(auth_client):
    order = MaterialOrder.objects.create(user=auth_client.user, status='APPROVED', estimated_amount=50000)
    url = f'/api/v1/quest/orders/{order.pk}/'
    assert auth_client.get(url).status_code == 200
    assert auth_client.patch(url, {'estimated_amount': 1}).status_code == 405
    assert auth_client.delete(url).status_code == 405


# Discussions

def test_signed_out_visitors_never_post_as_someone_else(api_client, staff_user):
    club = Club.objects.create(name='Maths club', level=Level.objects.first())
    assert api_client.post('/api/v1/clubs/discussions/', {'club': club.pk, 'message': 'Hi'}).status_code == 401
    query = 'mutation { postDiscussionMessage(clubId: "%s", comment: "Hi") { success } }' % club.pk
    body = api_client.post('/graphql/', {'query': query}, format='json').json()
    assert 'sign in' in body['errors'][0]['message']
    assert not DiscussionMessage.objects.exists()
