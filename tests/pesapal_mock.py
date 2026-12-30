"""Helpers to fake PesaPal HTTP responses with the `responses` library."""
import re

import responses

from payments.gateways.pesapal import BASE_URLS

BASE = BASE_URLS['live']
TOKEN_URL = f'{BASE}/api/Auth/RequestToken'
SUBMIT_URL = f'{BASE}/api/Transactions/SubmitOrderRequest'
STATUS_URL = re.compile(re.escape(f'{BASE}/api/Transactions/GetTransactionStatus') + r'.*')

STATUS_PAYLOADS = {
    'COMPLETED': {'status_code': 1, 'payment_status_description': 'Completed', 'payment_method': 'MTN UG'},
    'FAILED': {'status_code': 2, 'payment_status_description': 'Failed', 'payment_method': 'MTN UG'},
    'REVERSED': {'status_code': 3, 'payment_status_description': 'Reversed', 'payment_method': 'MTN UG'},
    'INVALID': {'status_code': 0, 'payment_status_description': 'INVALID', 'payment_method': ''},
}


def add_token(rsps):
    rsps.add(responses.POST, TOKEN_URL, json={'token': 'tok', 'expiryDate': '2099-01-01T00:00:00Z'})


def add_submit(rsps, tracking_id='trk-new', redirect_url='https://pay.example/checkout'):
    rsps.add(responses.POST, SUBMIT_URL, json={
        'order_tracking_id': tracking_id, 'merchant_reference': 'x', 'redirect_url': redirect_url, 'status': '200',
    })


def add_status(rsps, status):
    rsps.add(responses.GET, STATUS_URL, json={**STATUS_PAYLOADS[status], 'status': '200'})
