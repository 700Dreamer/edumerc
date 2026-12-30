from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone
from django_q.models import Schedule


def next_local(hour, minute=0):
    """The next time the clock in Uganda shows hour:minute."""
    zone = ZoneInfo(getattr(settings, 'DISPLAY_TIME_ZONE', 'Africa/Kampala'))
    now = timezone.now().astimezone(zone)
    run = datetime.combine(now.date(), time(hour, minute), tzinfo=zone)
    return run if run > now else run + timedelta(days=1)


# name -> (function path, schedule fields)
def schedules():
    return {
        'payments_verify_pending': (
            'payments.services.verify_pending_payments',
            {'schedule_type': Schedule.MINUTES, 'minutes': 10},
        ),
        'shop_expire_unpaid_orders': (
            'edushop.orders.expire_unpaid_orders',
            {'schedule_type': Schedule.MINUTES, 'minutes': 10},
        ),
        'shop_chase_unpaid_orders': (
            'edushop.jobs.chase_unpaid_orders',
            {'schedule_type': Schedule.MINUTES, 'minutes': 15},
        ),
        'shop_report_stuck_orders': (
            'edushop.jobs.report_stuck_orders',
            {'schedule_type': Schedule.DAILY, 'next_run': next_local(6, 0)},
        ),
        'admin_morning_digest': (
            'notifications.digest.send_morning_digest',
            {'schedule_type': Schedule.DAILY, 'next_run': next_local(7, 0)},
        ),
        'clubs_membership_reminders': (
            'educlubs.jobs.membership_reminders',
            {'schedule_type': Schedule.HOURLY},
        ),
        'shop_booklist_reminders': (
            'edushop.engagement.send_booklist_reminders',
            {'schedule_type': Schedule.DAILY, 'next_run': next_local(8, 0)},
        ),
        'shop_review_requests': (
            'edushop.engagement.send_review_requests',
            {'schedule_type': Schedule.DAILY, 'next_run': next_local(17, 0)},
        ),
        'shop_cart_reminders': (
            'edushop.engagement.send_cart_reminders',
            {'schedule_type': Schedule.HOURLY},
        ),
        'search_read_changes': (
            'search.index.read_changes',
            {'schedule_type': Schedule.MINUTES, 'minutes': 5},
        ),
        'search_rebuild': (
            'search.index.rebuild',
            {'schedule_type': Schedule.DAILY, 'next_run': next_local(3, 0)},
        ),
        'mail_retry_failed': (
            'notifications.mailer.retry_failed',
            {'schedule_type': Schedule.MINUTES, 'minutes': 30},
        ),
        'mail_prune_logs': (
            'notifications.mailer.prune_logs',
            {'schedule_type': Schedule.WEEKLY},
        ),
    }


class Command(BaseCommand):
    help = 'Create or update the recurring background tasks. Safe to run on every deploy.'

    def handle(self, *args, **options):
        for name, (func, fields) in schedules().items():
            existing = Schedule.objects.filter(name=name).first()
            if existing and existing.schedule_type == fields['schedule_type'] and 'next_run' in fields:
                # Keep the running timetable of daily jobs; only the function may have moved.
                fields = {k: v for k, v in fields.items() if k != 'next_run'}
            _, created = Schedule.objects.update_or_create(
                name=name, defaults={'func': func, 'repeats': -1, **fields},
            )
            self.stdout.write(f"{'created' if created else 'updated'} {name}")
