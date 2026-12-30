import base64
import email
import json
from unittest import mock

import pytest
from django.core.mail import EmailMultiAlternatives, get_connection

from notifications import backends
from notifications.backends import GmailAPIBackend, GmailConfigError, load_credentials
from notifications.mailer import Mailer
from notifications.models import EmailLog
from notifications.sample_data import sample_context

GMAIL = 'notifications.backends.GmailAPIBackend'
TOKEN = json.dumps({
    'token': 'access', 'refresh_token': 'refresh', 'client_id': 'id', 'client_secret': 'secret',
    'token_uri': 'https://oauth2.googleapis.com/token', 'scopes': backends.SCOPES,
})


@pytest.fixture
def gmail(settings):
    """Gmail backend with a fake API client; returns the list of raw messages sent."""
    settings.EMAIL_BACKEND = GMAIL
    settings.GMAIL_TOKEN_JSON = TOKEN
    GmailAPIBackend.reset()
    class Sent(list):
        build = None

    sent = Sent()
    service = mock.MagicMock()

    def send(userId, body):
        sent.append(email.message_from_bytes(base64.urlsafe_b64decode(body['raw'])))
        return mock.Mock(execute=lambda: {'id': 'abc'})

    service.users.return_value.messages.return_value.send.side_effect = send
    creds = mock.Mock(valid=True)
    with mock.patch.object(backends, 'load_credentials', return_value=creds), \
            mock.patch('googleapiclient.discovery.build', return_value=service) as build:
        sent.build = build
        yield sent
    GmailAPIBackend.reset()


def test_sends_html_with_text_alternative(gmail):
    msg = EmailMultiAlternatives('Hello', 'plain body', 'EduMerc <shop@example.com>', ['a@example.com'],
                                 bcc=['b@example.com'], headers={'List-Unsubscribe': '<https://x/u>'})
    msg.attach_alternative('<p>html body</p>', 'text/html')
    assert get_connection().send_messages([msg]) == 1

    out = gmail[0]
    assert out['To'] == 'a@example.com'
    assert out['Bcc'] == 'b@example.com'
    assert out['Subject'] == 'Hello'
    assert out['List-Unsubscribe'] == '<https://x/u>'
    types = [part.get_content_type() for part in out.walk()]
    assert 'text/plain' in types and 'text/html' in types


def test_client_is_built_once_per_process(gmail):
    for _ in range(3):
        EmailMultiAlternatives('Hi', 'x', None, ['a@example.com']).send()
    assert len(gmail) == 3
    assert gmail.build.call_count == 1


@pytest.mark.django_db
def test_mailer_logs_sent_through_gmail(gmail, settings, django_capture_on_commit_callbacks):
    settings.MAIL_SYNC = True
    with django_capture_on_commit_callbacks(execute=True):
        log = Mailer.send('customer.payment_failed', 'a@example.com', sample_context('customer.payment_failed'))
    log.refresh_from_db()
    assert log.status == EmailLog.STATUS_SENT
    assert len(gmail) == 1


@pytest.mark.django_db
def test_api_error_marks_log_failed_and_resets_client(settings, django_capture_on_commit_callbacks):
    settings.EMAIL_BACKEND = GMAIL
    settings.MAIL_SYNC = True
    GmailAPIBackend.reset()
    service = mock.MagicMock()
    service.users.return_value.messages.return_value.send.return_value.execute.side_effect = RuntimeError('401')
    with mock.patch.object(backends, 'load_credentials', return_value=mock.Mock(valid=True)), \
            mock.patch('googleapiclient.discovery.build', return_value=service), \
            django_capture_on_commit_callbacks(execute=True):
        log = Mailer.send('customer.payment_failed', 'a@example.com', sample_context('customer.payment_failed'))
    log.refresh_from_db()
    assert log.status == EmailLog.STATUS_FAILED
    assert '401' in log.reason
    assert GmailAPIBackend._service is None


def test_missing_token_is_a_clear_error(settings):
    settings.GMAIL_TOKEN_JSON = ''
    with pytest.raises(GmailConfigError, match='GMAIL_TOKEN_JSON is not set'):
        load_credentials()
    with pytest.raises(GmailConfigError, match='not valid JSON'):
        load_credentials('{nope')


def test_expired_token_is_refreshed():
    info = json.loads(TOKEN)
    with mock.patch('google.oauth2.credentials.Credentials.refresh') as refresh:
        load_credentials(json.dumps(info))
    refresh.assert_called_once()


@pytest.mark.parametrize('env,expected', [
    ({'GMAIL_TOKEN_JSON': TOKEN, 'EMAIL_HOST': 'smtp.x'}, 'gmail'),
    ({'EMAIL_HOST': 'smtp.x'}, 'smtp'),
    ({}, 'console'),
    ({'GMAIL_TOKEN_JSON': TOKEN, 'EMAIL_HOST': 'smtp.x', 'EMAIL_TRANSPORT': 'smtp'}, 'smtp'),
])
def test_transport_choice(env, expected):
    import subprocess
    import sys
    import os
    # Blank values in the environment stop the local .env from filling them in.
    full_env = {k: v for k, v in os.environ.items() if k != 'EMAIL_BACKEND'}
    full_env.update({'GMAIL_TOKEN_JSON': '', 'EMAIL_HOST': '', 'EMAIL_TRANSPORT': ''}, **env)
    full_env['DJANGO_SETTINGS_MODULE'] = 'config.settings'
    # Settings read the environment at import time, so check them in a fresh interpreter.
    out = subprocess.run(
        [sys.executable, '-c', 'from django.conf import settings; print(settings.EMAIL_TRANSPORT, settings.EMAIL_BACKEND)'],
        env=full_env, capture_output=True, text=True, cwd=os.path.dirname(os.path.dirname(__file__)),
    )
    assert out.returncode == 0, out.stderr
    transport, backend = out.stdout.split()
    assert transport == expected
    assert backend.endswith({'gmail': 'GmailAPIBackend', 'smtp': 'smtp.EmailBackend',
                             'console': 'console.EmailBackend'}[expected])
