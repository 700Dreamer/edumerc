import datetime
from decimal import Decimal

import factory
from django.contrib.auth import get_user_model

from educlubs.models import Level
from edushop.models import Category, Product, ProductVariant


class UserFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = get_user_model()
        django_get_or_create = ('username',)
        skip_postgeneration_save = True

    username = factory.Sequence(lambda n: f'user{n}')
    email = factory.LazyAttribute(lambda o: f'{o.username}@example.com')
    first_name = factory.Faker('first_name')
    last_name = factory.Faker('last_name')
    role = 'STUDENT'
    password = factory.PostGenerationMethodCall('set_password', 'pass1234')

    @factory.post_generation
    def _save(obj, create, extracted, **kwargs):
        if create:
            obj.save()


class CategoryFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Category
        django_get_or_create = ('slug',)

    name = factory.Sequence(lambda n: f'Category {n}')
    slug = factory.Sequence(lambda n: f'category-{n}')


class ProductFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Product

    category = factory.SubFactory(CategoryFactory)
    title = factory.Sequence(lambda n: f'Product {n}')
    price = Decimal('10000.00')
    stock = 10
    sku = factory.Sequence(lambda n: f'SKU-{n:05d}')


class ProductVariantFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = ProductVariant

    product = factory.SubFactory(ProductFactory)
    name = factory.Sequence(lambda n: f'Size {n}')
    stock = 5


class TransactionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = 'payments.Transaction'

    user = factory.SubFactory(UserFactory)
    amount = Decimal('50000.00')
    description = 'Test payment'
    merchant_reference = factory.Sequence(lambda n: f'TEST-{n:06d}')
    order_tracking_id = factory.Sequence(lambda n: f'trk-{n:06d}')
    transaction_type = 'ORDER'
    status = 'PENDING'


class ClubFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = 'educlubs.Club'

    name = factory.Sequence(lambda n: f'Club {n}')
    icon = 'book'
    level = factory.LazyFunction(lambda: Level.objects.first())
    price = Decimal('5000.00')
    subscription_duration_days = 90


class MaterialOrderFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = 'eduquest.MaterialOrder'

    user = factory.SubFactory(UserFactory)
    status = 'APPROVED'
    school_name = 'Test School'
    estimated_amount = Decimal('120000.00')


class CoachFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = 'educoach.Coach'

    user = factory.SubFactory(UserFactory, role='TEACHER', is_coach=True)
    title = 'Science coach'
    experience = '5 years'
    price_per_hour = Decimal('30000.00')


class CoachingSessionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = 'educoach.CoachingSession'

    coach = factory.SubFactory(CoachFactory)
    student = factory.SubFactory(UserFactory)
    date = factory.Faker('future_date')
    start_time = datetime.time(10, 0)
    duration = 1
    status = 'confirmed'
