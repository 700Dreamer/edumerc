import pytest
import responses
from django.core.cache import cache
from rest_framework.test import APIClient

from tests.factories import UserFactory
from tests.pesapal_mock import add_token


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def _http_mock():
    """All outgoing HTTP from `requests` is mocked; an unregistered URL raises ConnectionError."""
    with responses.RequestsMock(assert_all_requests_are_fired=False) as rsps:
        yield rsps


@pytest.fixture
def pesapal(_http_mock):
    """Mocked PesaPal API with a valid token; register responses with tests.pesapal_mock."""
    add_token(_http_mock)
    return _http_mock


@pytest.fixture
def delivery(db):
    """Checkout details for a home delivery in a test zone (fee 3,000)."""
    from edushop.models import DeliveryZone
    zone = DeliveryZone.objects.create(name='Test zone', fee=3000, eta='1 day')
    return {
        'delivery_method': 'DELIVERY',
        'address': {'recipient_name': 'Test Buyer', 'phone': '0772000000', 'zone_id': zone.pk,
                    'address_line': 'Plot 1, Kampala Road'},
        'zone': zone,
    }


def checkout_data(delivery, **extra):
    data = {k: v for k, v in delivery.items() if k != 'zone'}
    data.update(extra)
    return data


@pytest.fixture
def api_client():
    return APIClient()


@pytest.fixture
def user(db):
    return UserFactory()


@pytest.fixture
def staff_user(db):
    return UserFactory(is_staff=True, is_superuser=True, role='ADMIN')


@pytest.fixture
def auth_client(user):
    client = APIClient()
    client.force_authenticate(user=user)
    client.user = user
    return client


@pytest.fixture
def staff_client(staff_user):
    client = APIClient()
    client.force_authenticate(user=staff_user)
    client.user = staff_user
    return client
