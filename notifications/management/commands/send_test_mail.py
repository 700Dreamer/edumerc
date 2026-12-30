from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.test.utils import override_settings

from notifications.events import MAIL_EVENTS
from notifications.mailer import Mailer
from notifications.sample_data import SAMPLES, sample_context


class Command(BaseCommand):
    help = 'Send one email event (or all) with sample content to an address, to check how it looks.'

    def add_arguments(self, parser):
        parser.add_argument('event', help='Event key, or "all". Use --list to see the keys.', nargs='?')
        parser.add_argument('email', nargs='?')
        parser.add_argument('--list', action='store_true', help='List the event keys and exit.')
        parser.add_argument('--queue', action='store_true',
                            help='Send through the background worker instead of right away.')

    def handle(self, *args, **options):
        if options['list']:
            for key, event in MAIL_EVENTS.items():
                self.stdout.write(f'{key:32} {event.audience:6} {event.description}')
            return
        event, email = options['event'], options['email']
        if not event or not email:
            raise CommandError('Usage: send_test_mail <event|all> <email>   (or --list)')
        keys = list(MAIL_EVENTS) if event == 'all' else [event]
        unknown = [k for k in keys if k not in MAIL_EVENTS or k not in SAMPLES]
        if unknown:
            raise CommandError(f'No such event or no sample for: {", ".join(unknown)}')

        self.stdout.write(f'Transport: {settings.EMAIL_TRANSPORT}  ({settings.EMAIL_BACKEND})  from {settings.DEFAULT_FROM_EMAIL}')
        with override_settings(MAIL_SYNC=not options['queue']):
            for key in keys:
                log = Mailer.send(key, email, sample_context(key), meta={'test': True})
                if log is not None:
                    log.refresh_from_db()
                status = log.status if log else 'error'
                style = self.style.SUCCESS if status in ('sent', 'queued') else self.style.ERROR
                reason = f' – {log.reason}' if log is not None and log.reason else ''
                self.stdout.write(style(f'{key:32} {status}{reason}'))
