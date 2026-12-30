"""Usernames people never have to choose, and password reset by email."""
import re

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode

from notifications.format import first_name, frontend
from notifications.mailer import Mailer


def unique_username(first='', last='', email=''):
    """'sarah.namubiru', then 'sarah.namubiru2' and so on. Falls back to the start of the email address."""
    def clean(text):
        return re.sub(r'[^\w]', '', (text or '').lower())

    base = '.'.join(part for part in (clean(first), clean(last)) if part) or clean((email or '').split('@')[0]) or 'member'
    base = base[:140]
    username, number = base, 1
    while get_user_model().objects.filter(username__iexact=username).exists():
        number += 1
        username = f'{base}{number}'
    return username


def find_by_email(email):
    """The account for an address, however its capitals were typed."""
    users = get_user_model().objects
    return users.filter(email=email).first() or users.filter(email__iexact=email).first()


def send_password_reset(user):
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    return Mailer.send('customer.password_reset', user.email, {
        'name': first_name(user, 'there'),
        'minutes': settings.PASSWORD_RESET_TIMEOUT // 60,
        'button': {'text': 'Choose a new password', 'url': frontend(f'/reset-password?u={uid}&t={token}')},
    }, user=user, dedupe_key=f'password-reset:{user.pk}', dedupe_hours=1 / 60)  # at most one a minute


def user_from_reset_link(uid, token):
    """The account a reset link belongs to, or None if it is wrong, used or too old."""
    try:
        user = get_user_model().objects.get(pk=urlsafe_base64_decode(uid or '').decode(), is_active=True)
    except (ValueError, OverflowError, get_user_model().DoesNotExist):
        return None
    return user if default_token_generator.check_token(user, token or '') else None
