import io

import pytest
from django.conf import settings
from django.core.management import call_command
from django_q.models import Schedule
from django_q.tasks import async_task, result, schedule

from tests.factories import ProductFactory, UserFactory


def test_tests_use_a_local_database():
    assert settings.DATABASES['default']['HOST'] in {'localhost', '127.0.0.1', 'postgres', 'db'}


def test_no_missing_migrations(db):
    out = io.StringIO()
    call_command('makemigrations', '--check', '--dry-run', stdout=out)
    assert 'No changes detected' in out.getvalue()


@pytest.mark.django_db
def test_user_factory_creates_profile():
    user = UserFactory()
    assert user.check_password('pass1234')
    assert user.profile is not None


@pytest.mark.django_db
def test_product_factory():
    product = ProductFactory()
    assert product.pk and product.category_id


@pytest.mark.django_db
def test_task_runs_inline_in_sync_mode():
    task_id = async_task('math.floor', 2.7)
    assert result(task_id) == 2


@pytest.mark.django_db
def test_schedule_is_stored():
    schedule('math.floor', 1.5, name='heartbeat-check', schedule_type=Schedule.MINUTES, minutes=10)
    assert Schedule.objects.filter(name='heartbeat-check', minutes=10).exists()


@pytest.mark.django_db
def test_auth_client_can_reach_cart(auth_client):
    response = auth_client.get('/api/v1/shop/cart/')
    assert response.status_code == 200


@pytest.mark.django_db
def test_anonymous_cannot_reach_cart(api_client):
    response = api_client.get('/api/v1/shop/cart/')
    assert response.status_code in (401, 403)


@pytest.mark.django_db
def test_profile_endpoint_returns_default_avatar(auth_client):
    response = auth_client.get('/api/v1/auth/profile/me/')
    assert response.status_code == 200
    assert 'api.dicebear.com' in response.json()['profile']['avatar']


@pytest.mark.django_db
def test_profile_counts_orders_without_loading_them(auth_client, django_assert_max_num_queries):
    from edushop.models import Order
    for _ in range(12):
        Order.objects.create(user=auth_client.user, total_price=1000)
    with django_assert_max_num_queries(12):
        body = auth_client.get('/api/v1/auth/profile/me/').json()
    assert body['orders_count'] == 12
    assert 'orders' not in body
