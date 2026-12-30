"""
Marketing consent: signed links that let someone stop offers and reminders in one click,
without signing in, and the List-Unsubscribe headers mail apps show as an "Unsubscribe" button.
"""
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.utils import timezone

from .format import frontend

SALT = 'edumerc.marketing-unsubscribe'


def make_token(user):
    return signing.Signer(salt=SALT).sign(str(user.pk))


def read_token(token):
    """The user the token was made for, or None if it was altered or the user is gone."""
    try:
        pk = signing.Signer(salt=SALT).unsign(token or '')
    except signing.BadSignature:
        return None
    return get_user_model().objects.filter(pk=pk).select_related('profile').first()


def unsubscribe_page(user):
    return frontend(f'/unsubscribe?t={make_token(user)}')


def one_click_url(user):
    return f"{settings.BACKEND_URL.rstrip('/')}/api/v1/auth/unsubscribe/?t={make_token(user)}"


def set_marketing(user, opted_in):
    profile = user.profile
    if profile.marketing_opt_in != bool(opted_in) or profile.marketing_opt_in_at is None:
        profile.marketing_opt_in = bool(opted_in)
        profile.marketing_opt_in_at = timezone.now()
        profile.save(update_fields=['marketing_opt_in', 'marketing_opt_in_at', 'updated_at'])
    return profile.marketing_opt_in
