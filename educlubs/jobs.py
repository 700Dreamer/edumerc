"""Scheduled club jobs: membership reminders and expiry."""
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from core.jobs import tracked
from notifications.format import first_name, fmt_date, frontend, money, to_display_tz
from notifications.mailer import Mailer

from .club_models import ClubSubscription

# Days before the end on which a reminder goes out.
REMINDER_DAYS = (7, 1)


def membership_context(sub):
    club = sub.club
    days = club.subscription_duration_days
    ends = to_display_tz(sub.expires_at)
    return {
        'name': first_name(sub.user),
        'club_name': club.name,
        'ends_on': fmt_date(ends.date()),
        'price': money(club.price),
        'renew_label': f'Renew for {days} days' if days > 0 else 'Renew your membership',
        'button': {'text': 'Renew membership', 'url': frontend(f'/club/{club.pk}')},
    }


@tracked('clubs_membership_reminders')
def membership_reminders():
    """Hourly: remind members before their access ends, and close memberships that have ended."""
    now = timezone.now()
    summary = {'reminded': 0, 'expired': 0}
    active = ClubSubscription.objects.filter(status='active', expires_at__isnull=False).select_related('club', 'user')

    for days in REMINDER_DAYS:
        window_start = now + timedelta(days=days - 1)
        window_end = now + timedelta(days=days)
        for sub in active.filter(expires_at__gt=window_start, expires_at__lte=window_end):
            context = membership_context(sub)
            context['when'] = 'tomorrow' if days == 1 else f'in {days} days'
            log = Mailer.send(
                'customer.club_expiring', sub.user.email, context, user=sub.user, about=sub,
                # One reminder per window and per membership period.
                dedupe_key=f'club_expiring:{sub.pk}:{days}:{sub.expires_at:%Y%m%d}',
            )
            summary['reminded'] += int(bool(log) and log.status != 'skipped')

    for sub in active.filter(expires_at__lte=now):
        sub.status = 'expired'
        sub.save(update_fields=['status', 'updated_at'])
        Mailer.send(
            'customer.club_expired', sub.user.email, membership_context(sub), user=sub.user, about=sub,
            dedupe_key=f'club_expired:{sub.pk}:{sub.expires_at:%Y%m%d}',
        )
        summary['expired'] += 1
    return summary


def can_renew(sub, now=None):
    """Members may renew early once their access is within the renewal window."""
    now = now or timezone.now()
    if sub is None or sub.status != 'active' or sub.expires_at is None:
        return False
    return sub.expires_at - now <= timedelta(days=settings.CLUB_RENEW_WINDOW_DAYS)
