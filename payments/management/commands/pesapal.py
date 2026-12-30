from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from payments.gateways.pesapal import PesaPalError, PesaPalGateway


class Command(BaseCommand):
    help = (
        'PesaPal setup. "check": test the keys and list registered IPN URLs. '
        '"register-ipn <url>": register an IPN URL and print its id for PESAPAL_IPN_ID.'
    )

    def add_arguments(self, parser):
        parser.add_argument('action', choices=['check', 'register-ipn'])
        parser.add_argument('url', nargs='?', help='IPN URL, e.g. https://api.example.com/api/v1/ipn/handler/')
        parser.add_argument('--method', choices=['GET', 'POST'], default='GET',
                            help='How PesaPal calls the IPN URL (default GET).')

    def handle(self, *args, **options):
        gateway = PesaPalGateway()
        self.stdout.write(f'Environment: {gateway.env}  ({gateway.base_url})')
        try:
            if options['action'] == 'check':
                self._check(gateway)
            else:
                self._register(gateway, options['url'], options['method'])
        except PesaPalError as exc:
            raise CommandError(str(exc)) from exc

    def _check(self, gateway):
        gateway.get_token(force_refresh=True)
        self.stdout.write(self.style.SUCCESS('Keys accepted.'))
        ipns = gateway._request('get', '/api/URLSetup/GetIpnList') or []
        configured = settings.PESAPAL_IPN_ID
        found = False
        for ipn in ipns:
            mark = '*' if ipn.get('ipn_id') == configured else ' '
            found = found or mark == '*'
            self.stdout.write(
                f" {mark} {ipn.get('ipn_id')}  {ipn.get('ipn_notification_type_description')}  "
                f"{ipn.get('ipn_status_decription')}  {ipn.get('url')}"
            )
        if not found:
            self.stdout.write(self.style.ERROR(
                f'PESAPAL_IPN_ID ({configured}) is not registered for these keys. '
                'Run "pesapal register-ipn <url>" and set PESAPAL_IPN_ID.'
            ))
        else:
            self.stdout.write(f'PESAPAL_IPN_ID is the one marked *. Callback: {settings.PESAPAL_CALLBACK_URL}')

    def _register(self, gateway, url, method):
        if not url:
            raise CommandError('Give the IPN URL: pesapal register-ipn https://…/api/v1/ipn/handler/')
        data = gateway._request('post', '/api/URLSetup/RegisterIPN', json={
            'url': url, 'ipn_notification_type': method,
        })
        ipn_id = data.get('ipn_id')
        if not ipn_id:
            raise CommandError(f'Unexpected response: {data}')
        self.stdout.write(self.style.SUCCESS(f'Registered. Set PESAPAL_IPN_ID={ipn_id}'))
