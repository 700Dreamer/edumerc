"""Signing up, signing in and choosing a new password."""
import re
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.core import mail

from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

AUTH = '/api/v1/auth/'
PERSON = {'first_name': 'Sarah', 'last_name': 'Namubiru', 'email': 'sarah@example.com', 'password': 'blue-Mango-42'}


def register(client, **changes):
    return client.post(f'{AUTH}register/', {**PERSON, **changes})


def test_username_is_made_from_the_name(api_client):
    assert register(api_client).json()['username'] == 'sarah.namubiru'
    assert register(api_client, email='other@example.com').json()['username'] == 'sarah.namubiru2'


def test_an_email_has_one_account_whatever_its_capitals(api_client):
    register(api_client)
    response = register(api_client, email='SARAH@example.com')
    assert response.status_code == 400
    assert response.json() == {'email': ['This email already has an account.']}


@pytest.mark.parametrize('password', ['short1', '1234567890', 'password123', 'namubiru1'])
def test_weak_passwords_are_refused(api_client, password):
    response = register(api_client, password=password)
    assert response.status_code == 400
    assert list(response.json()) == ['password']


def test_sign_in_ignores_capitals_in_the_email(api_client):
    register(api_client)
    response = api_client.post(f'{AUTH}login/', {'email': 'Sarah@Example.com', 'password': PERSON['password']})
    assert response.status_code == 200
    assert api_client.post(f'{AUTH}login/', {'email': PERSON['email'], 'password': 'wrong'}).status_code == 400


def test_google_says_when_the_account_is_new(api_client, settings):
    settings.GOOGLE_OAUTH2_CLIENT_ID = 'test'
    info = {'email': 'grace@example.com', 'given_name': 'Grace', 'family_name': 'Auma'}
    with mock.patch('users.views.id_token.verify_oauth2_token', return_value=info):
        first = api_client.post(f'{AUTH}google/', {'id_token': 'x'}).json()
        second = api_client.post(f'{AUTH}google/', {'id_token': 'x'}).json()
    assert (first['is_new'], second['is_new']) == (True, False)
    assert get_user_model().objects.get(email='grace@example.com').username == 'grace.auma'


class TestForgottenPassword:
    @pytest.fixture
    def member(self):
        return UserFactory(email='sarah@example.com', first_name='Sarah')

    def ask(self, client, capture, email='sarah@example.com'):
        with capture(execute=True):
            return client.post(f'{AUTH}password/forgot/', {'email': email})

    def link(self):
        uid, token = re.search(r'reset-password\?u=([\w-]+)&t=([\w-]+)', mail.outbox[-1].body).groups()
        return {'uid': uid, 'token': token}

    def test_the_emailed_link_changes_the_password_once(self, api_client, member, django_capture_on_commit_callbacks):
        assert self.ask(api_client, django_capture_on_commit_callbacks, 'SARAH@example.com').status_code == 200
        assert mail.outbox[-1].to == ['sarah@example.com']
        link = self.link()
        response = api_client.post(f'{AUTH}password/reset/', {**link, 'password': 'green-Papaya-7'})
        assert response.status_code == 200 and response.json()['access']
        assert api_client.post(f'{AUTH}login/', {'email': member.email, 'password': 'green-Papaya-7'}).status_code == 200
        again = api_client.post(f'{AUTH}password/reset/', {**link, 'password': 'other-Papaya-8'})
        assert again.status_code == 400 and again.json()['code'] == 'link_expired'

    def test_a_weak_choice_keeps_the_link_usable(self, api_client, member, django_capture_on_commit_callbacks):
        self.ask(api_client, django_capture_on_commit_callbacks)
        link = self.link()
        assert 'password' in api_client.post(f'{AUTH}password/reset/', {**link, 'password': '12345678'}).json()
        assert api_client.post(f'{AUTH}password/reset/', {**link, 'password': 'green-Papaya-7'}).status_code == 200

    def test_unknown_addresses_get_the_same_answer_and_no_email(self, api_client, member, django_capture_on_commit_callbacks):
        known = self.ask(api_client, django_capture_on_commit_callbacks)
        unknown = self.ask(api_client, django_capture_on_commit_callbacks, 'nobody@example.com')
        assert (known.status_code, known.json()) == (unknown.status_code, unknown.json())
        assert len(mail.outbox) == 1

    def test_asking_twice_in_a_row_sends_one_email(self, api_client, member, django_capture_on_commit_callbacks):
        self.ask(api_client, django_capture_on_commit_callbacks)
        self.ask(api_client, django_capture_on_commit_callbacks)
        assert len(mail.outbox) == 1

    @pytest.mark.parametrize('link', [{}, {'uid': '!!', 'token': 'x'}, {'uid': 'OTk5OTk', 'token': 'x-y'}])
    def test_forged_links_are_refused(self, api_client, link):
        response = api_client.post(f'{AUTH}password/reset/', {**link, 'password': 'green-Papaya-7'})
        assert response.status_code == 400 and response.json()['code'] == 'link_expired'
