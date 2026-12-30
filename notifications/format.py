"""Formatting shared by emails and receipts: money, dates in Uganda time, links."""
from zoneinfo import ZoneInfo

from django.conf import settings
from django.urls import reverse
from django.utils import timezone


def money(amount, currency='UGX'):
    try:
        return f'{currency} {int(round(amount)):,}'
    except (TypeError, ValueError):
        return f'{currency} {amount}'


def frontend(path):
    return f"{getattr(settings, 'FRONTEND_URL', '').rstrip('/')}{path}"


def admin_url(viewname, *args):
    base = getattr(settings, 'BACKEND_URL', '').rstrip('/')
    try:
        return f'{base}{reverse(viewname, args=args)}'
    except Exception:
        return base


def display_name(user):
    return (user.get_full_name() or user.username) if user else ''


def first_name(user, fallback=''):
    if not user:
        return fallback
    return (user.first_name or '').strip() or display_name(user) or fallback


def to_display_tz(value):
    if not timezone.is_aware(value):
        return value
    return timezone.localtime(value, ZoneInfo(getattr(settings, 'DISPLAY_TIME_ZONE', 'Africa/Kampala')))


def fmt_date(value):
    """'5 Dec 2026, 10:42' for a moment in time, '5 Dec 2026' for a date."""
    if not value:
        return ''
    if hasattr(value, 'hour') and hasattr(value, 'tzinfo'):
        value = to_display_tz(value)
        return f'{value.day} {value:%b %Y, %H:%M}'
    return f'{value.day} {value:%b %Y}'


def fmt_day(value):
    """'Friday 5 December' (or a date in another year with the year)."""
    if not value:
        return ''
    if hasattr(value, 'hour') and hasattr(value, 'tzinfo'):
        value = to_display_tz(value)
    today = to_display_tz(timezone.now()).date()
    text = f'{value:%A} {value.day} {value:%B}'
    return text if value.year == today.year else f'{text} {value.year}'


def fmt_time(value):
    if not value:
        return ''
    if hasattr(value, 'tzinfo') and hasattr(value, 'date'):
        value = to_display_tz(value)
    return value.strftime('%H:%M')


def absolute_media(url):
    """Media URLs are absolute on cloud storage; make local ones absolute too."""
    if not url:
        return ''
    if url.startswith('http'):
        return url
    return f"{getattr(settings, 'BACKEND_URL', '').rstrip('/')}{url}"
