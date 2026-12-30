"""
Settings for the test suite (pytest).

The database is always a local one, configured with TEST_DB_* variables, so the
suite can never touch a shared or production database even when DB_* points at one.
"""
from decouple import config

from .settings import *  # noqa: F401,F403

DEBUG = False

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': config('TEST_DB_NAME', default='edumerc_dev'),
        'USER': config('TEST_DB_USER', default='edumerc'),
        'PASSWORD': config('TEST_DB_PASSWORD', default='edumerc'),
        'HOST': config('TEST_DB_HOST', default='localhost'),
        'PORT': config('TEST_DB_PORT', default='5432'),
        'CONN_MAX_AGE': 0,
        'TEST': {'NAME': config('TEST_DB_TEST_NAME', default='test_edumerc')},
    }
}

_ALLOWED_TEST_DB_HOSTS = {'localhost', '127.0.0.1', 'postgres', 'db'}
if DATABASES['default']['HOST'] not in _ALLOWED_TEST_DB_HOSTS:
    raise RuntimeError(
        f"Refusing to run tests against database host {DATABASES['default']['HOST']!r}. "
        "Point TEST_DB_HOST at a local Postgres."
    )

# Files go to memory, never to the cloud bucket.
STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}
MEDIA_URL = '/media/'

EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'

PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']

CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}

# Tests supply their own stand-in for the language model.
SEARCH_BY_MEANING = False

# Tasks run inline in tests.
Q_CLUSTER = {**Q_CLUSTER, 'sync': True}  # noqa: F405

# Outbound payment calls are mocked in tests; these keep any accidental call off the live gateway.
PESAPAL_CONSUMER_KEY = 'test-key'
PESAPAL_CONSUMER_SECRET = 'test-secret'
PESAPAL_IPN_ID = 'test-ipn'
PESAPAL_CALLBACK_URL = 'http://testserver/payment-status'

PESAPAL_ENV = 'live'
PESAPAL_BASE_URL = ''  # a local .env may point at a stand-in; the mocks expect the real host
