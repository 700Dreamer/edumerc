"""PesaPal API v3 client."""
import logging
from dataclasses import dataclass, field

import requests
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

BASE_URLS = {
    'sandbox': 'https://cybqa.pesapal.com/pesapalv3',
    'live': 'https://pay.pesapal.com/v3',
}

# PesaPal status_code -> local Transaction status
STATUS_CODES = {
    0: 'INVALID',
    1: 'COMPLETED',
    2: 'FAILED',
    3: 'REVERSED',
}

TOKEN_CACHE_KEY = 'pesapal:token:{env}'
TOKEN_TTL = 240  # PesaPal tokens last 5 minutes


class PesaPalError(Exception):
    pass


@dataclass
class SubmitResult:
    order_tracking_id: str
    redirect_url: str


@dataclass
class StatusResult:
    status: str  # one of STATUS_CODES values
    payment_method: str = ''
    confirmation_code: str = ''
    description: str = ''
    raw: dict = field(default_factory=dict)


class PesaPalGateway:
    def __init__(self):
        self.env = getattr(settings, 'PESAPAL_ENV', 'live')
        if self.env not in BASE_URLS:
            raise PesaPalError(f'Unknown PESAPAL_ENV {self.env!r}')
        # PESAPAL_BASE_URL overrides the environment's URL (e.g. a local stand-in during development).
        self.base_url = (getattr(settings, 'PESAPAL_BASE_URL', '') or BASE_URLS[self.env]).rstrip('/')
        self.consumer_key = settings.PESAPAL_CONSUMER_KEY
        self.consumer_secret = settings.PESAPAL_CONSUMER_SECRET
        self.ipn_id = settings.PESAPAL_IPN_ID
        self.timeout = (
            getattr(settings, 'PESAPAL_CONNECT_TIMEOUT', 5),
            getattr(settings, 'PESAPAL_READ_TIMEOUT', 20),
        )

    # -- auth ---------------------------------------------------------------
    def get_token(self, force_refresh=False):
        key = TOKEN_CACHE_KEY.format(env=self.env)
        token = None if force_refresh else cache.get(key)
        if token:
            return token

        data = self._request('post', '/api/Auth/RequestToken', auth=False, json={
            'consumer_key': self.consumer_key,
            'consumer_secret': self.consumer_secret,
        })
        token = data.get('token')
        if not token:
            raise PesaPalError(f'Token missing in response: {data}')
        cache.set(key, token, TOKEN_TTL)
        return token

    # -- orders -------------------------------------------------------------
    def submit_order(self, transaction, callback_url):
        user = transaction.user
        payload = {
            'id': str(transaction.merchant_reference),
            'currency': transaction.currency or 'UGX',
            'amount': int(transaction.amount),  # UGX has no minor unit
            'description': transaction.description[:100],
            'callback_url': callback_url,
            'notification_id': self.ipn_id,
            'billing_address': {
                'email_address': user.email,
                'country_code': 'UG',
                'first_name': user.first_name or user.username,
                'last_name': user.last_name or '',
            },
        }
        data = self._request('post', '/api/Transactions/SubmitOrderRequest', json=payload)
        if not data.get('redirect_url') or not data.get('order_tracking_id'):
            raise PesaPalError(f'Unexpected SubmitOrderRequest response: {data}')
        return SubmitResult(order_tracking_id=data['order_tracking_id'], redirect_url=data['redirect_url'])

    def get_transaction_status(self, order_tracking_id):
        data = self._request(
            'get', '/api/Transactions/GetTransactionStatus',
            params={'orderTrackingId': order_tracking_id},
        )
        if 'status_code' not in data:
            raise PesaPalError(f'Unexpected GetTransactionStatus response: {data}')
        return StatusResult(
            status=STATUS_CODES.get(data.get('status_code'), 'INVALID'),
            payment_method=data.get('payment_method') or '',
            confirmation_code=data.get('confirmation_code') or '',
            description=data.get('payment_status_description') or '',
            raw=data,
        )

    # -- transport ----------------------------------------------------------
    def _request(self, method, path, auth=True, retry_auth=True, **kwargs):
        headers = {'Accept': 'application/json', 'Content-Type': 'application/json'}
        if auth:
            headers['Authorization'] = f'Bearer {self.get_token()}'
        url = f'{self.base_url}{path}'
        try:
            response = requests.request(method, url, headers=headers, timeout=self.timeout, **kwargs)
        except requests.RequestException as exc:
            raise PesaPalError(f'{method.upper()} {path} failed: {exc}') from exc

        if response.status_code == 401 and auth and retry_auth:
            self.get_token(force_refresh=True)
            return self._request(method, path, auth=auth, retry_auth=False, **kwargs)

        if response.status_code != 200:
            raise PesaPalError(f'{method.upper()} {path} returned {response.status_code}: {response.text[:500]}')
        try:
            data = response.json()
        except ValueError as exc:
            raise PesaPalError(f'{method.upper()} {path} returned invalid JSON') from exc

        # PesaPal reports some errors with HTTP 200 and an "error" object.
        error = data.get('error') if isinstance(data, dict) else None
        if error and error.get('code') and 'status_code' not in data:
            raise PesaPalError(f'{path}: {error}')
        return data
