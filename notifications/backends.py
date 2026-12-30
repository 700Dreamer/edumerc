"""
Email backend that sends through the Gmail API with an OAuth token.

The token comes from GMAIL_TOKEN_JSON (generate it with generate_gmail_token.py).
Gmail sends as the account that authorised the token, so DEFAULT_FROM_EMAIL
should use that address (or an alias set up on that account).
"""
import base64
import json
import logging
import threading

from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

logger = logging.getLogger(__name__)

SCOPES = ['https://www.googleapis.com/auth/gmail.send']


class GmailConfigError(Exception):
    pass


def load_credentials(token_json=None):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    token_json = token_json if token_json is not None else getattr(settings, 'GMAIL_TOKEN_JSON', '')
    if not token_json:
        raise GmailConfigError('GMAIL_TOKEN_JSON is not set')
    try:
        info = json.loads(token_json)
    except ValueError as exc:
        raise GmailConfigError(f'GMAIL_TOKEN_JSON is not valid JSON: {exc}') from exc
    creds = Credentials.from_authorized_user_info(info, SCOPES)
    if not creds.valid:
        if not creds.refresh_token:
            raise GmailConfigError('GMAIL_TOKEN_JSON has no refresh_token; generate a new token')
        # Access tokens last an hour; the refresh token keeps working until revoked.
        creds.refresh(Request())
    return creds


class GmailAPIBackend(BaseEmailBackend):
    # One client per process; rebuilt when the access token expires.
    _lock = threading.Lock()
    _service = None
    _creds = None

    def __init__(self, fail_silently=False, **kwargs):
        super().__init__(fail_silently=fail_silently, **kwargs)

    @classmethod
    def _get_service(cls):
        with cls._lock:
            if cls._service is None or cls._creds is None or not cls._creds.valid:
                from googleapiclient.discovery import build

                cls._creds = load_credentials()
                cls._service = build('gmail', 'v1', credentials=cls._creds, cache_discovery=False)
            return cls._service

    @classmethod
    def reset(cls):
        with cls._lock:
            cls._service = None
            cls._creds = None

    def send_messages(self, email_messages):
        if not email_messages:
            return 0
        sent = 0
        try:
            service = self._get_service()
        except Exception:
            if not self.fail_silently:
                raise
            logger.exception('Gmail API is not configured')
            return 0
        for message in email_messages:
            if not message.recipients():
                continue
            mime = message.message()
            if message.bcc:
                # Gmail reads recipients from the headers and removes Bcc before delivery.
                mime['Bcc'] = ', '.join(message.bcc)
            raw = base64.urlsafe_b64encode(mime.as_bytes()).decode()
            try:
                service.users().messages().send(userId='me', body={'raw': raw}).execute()
                sent += 1
            except Exception:
                # A revoked or expired token: drop the cached client so the next send re-authenticates.
                self.reset()
                if not self.fail_silently:
                    raise
                logger.exception('Gmail API send failed')
        return sent
