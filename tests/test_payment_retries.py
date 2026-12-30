from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from edushop.models import Order
from educlubs.club_models import ClubSubscription
from payments.models import Transaction, Wallet
from tests.factories import (
    ClubFactory, CoachingSessionFactory, MaterialOrderFactory, TransactionFactory,
)
from tests.pesapal_mock import add_status, add_submit

pytestmark = pytest.mark.django_db


class TestShopOrderPay:
    def make_order(self, user, status='PENDING_PAYMENT', txn=None):
        return Order.objects.create(user=user, total_price=Decimal('8000'), status=status, transaction=txn)

    def test_pay_links_new_payment_to_order(self, auth_client, pesapal):
        order = self.make_order(auth_client.user)
        add_submit(pesapal, tracking_id='trk-order')
        response = auth_client.post(f'/api/v1/shop/orders/{order.id}/pay/')
        assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert order.transaction.transaction_type == 'SHOP'
        assert order.transaction.amount == Decimal('8000')
        assert response.json()['order_id'] == order.id

        add_status(pesapal, 'COMPLETED')
        auth_client.get('/api/v1/payments/status/', {'merchant_reference': order.transaction.merchant_reference})
        order.refresh_from_db()
        assert order.status == 'PAID'

    def test_paid_order_cannot_be_paid_again(self, auth_client):
        order = self.make_order(auth_client.user, status='PAID')
        assert auth_client.post(f'/api/v1/shop/orders/{order.id}/pay/').status_code == 400

    def test_open_payment_that_went_through_is_detected(self, auth_client, pesapal):
        txn = TransactionFactory(user=auth_client.user, transaction_type='SHOP')
        order = self.make_order(auth_client.user, txn=txn)
        add_status(pesapal, 'COMPLETED')
        response = auth_client.post(f'/api/v1/shop/orders/{order.id}/pay/')
        order.refresh_from_db()
        assert response.status_code == 400
        assert order.status == 'PAID'
        assert Transaction.objects.filter(user=auth_client.user).count() == 1

    def test_cannot_pay_someone_elses_order(self, auth_client, user):
        other_order = self.make_order(TransactionFactory().user)
        assert auth_client.post(f'/api/v1/shop/orders/{other_order.id}/pay/').status_code == 404


class TestRetryAfterAbandonedPayment:
    def test_quest_retry_allowed_while_old_payment_unpaid(self, auth_client, pesapal):
        old = TransactionFactory(user=auth_client.user, transaction_type='QUEST')
        m_order = MaterialOrderFactory(user=auth_client.user, transaction=old)
        add_status(pesapal, 'INVALID')  # customer never paid
        add_submit(pesapal, tracking_id='trk-retry')
        response = auth_client.post(f'/api/v1/quest/orders/{m_order.id}/initiate-payment/')
        assert response.status_code == 200, response.content
        m_order.refresh_from_db()
        assert m_order.transaction.order_tracking_id == 'trk-retry'

    def test_coach_retry_detects_payment_that_went_through(self, auth_client, pesapal):
        old = TransactionFactory(user=auth_client.user, transaction_type='COACH')
        session = CoachingSessionFactory(student=auth_client.user, transaction=old)
        add_status(pesapal, 'COMPLETED')
        response = auth_client.post(f'/api/v1/coach/sessions/{session.id}/initiate-payment/')
        session.refresh_from_db()
        assert response.status_code == 400
        assert session.payment_status == 'paid'

    def test_club_renewal_after_expiry_with_old_completed_payment(self, auth_client, pesapal):
        club = ClubFactory()
        old = TransactionFactory(user=auth_client.user, transaction_type='CLUB', status='COMPLETED')
        ClubSubscription.objects.create(
            user=auth_client.user, club=club, transaction=old, status='active',
            expires_at=timezone.now() - timedelta(days=1),
        )
        add_submit(pesapal)
        response = auth_client.post(f'/api/v1/clubs/clubs/{club.id}/join/')
        assert response.status_code == 200, response.content
        sub = ClubSubscription.objects.get(user=auth_client.user, club=club)
        assert sub.status == 'pending' and sub.transaction_id != old.id


class TestQuestWalletPayment:
    def test_wallet_pays_order(self, auth_client):
        Wallet.for_user(auth_client.user).credit(Decimal('200000'), 'TOPUP')
        m_order = MaterialOrderFactory(user=auth_client.user, estimated_amount=Decimal('120000'))
        response = auth_client.post(f'/api/v1/quest/orders/{m_order.id}/pay-with-wallet/')
        assert response.status_code == 200, response.content
        body = response.json()
        assert body['status'] == 'COMPLETED'
        assert body['links']['quest_orders'] == [m_order.id]
        m_order.refresh_from_db()
        assert m_order.status == 'PAID'
        wallet = Wallet.for_user(auth_client.user)
        assert wallet.balance == Decimal('80000')
        assert wallet.entries.filter(kind='PURCHASE', transaction=m_order.transaction).count() == 1

    def test_insufficient_balance_changes_nothing(self, auth_client):
        Wallet.for_user(auth_client.user).credit(Decimal('1000'), 'TOPUP')
        m_order = MaterialOrderFactory(user=auth_client.user)
        response = auth_client.post(f'/api/v1/quest/orders/{m_order.id}/pay-with-wallet/')
        assert response.status_code == 402
        m_order.refresh_from_db()
        assert m_order.status == 'APPROVED' and m_order.transaction is None
        assert not Transaction.objects.filter(user=auth_client.user).exists()
        assert Wallet.for_user(auth_client.user).balance == Decimal('1000')

    def test_unapproved_order_rejected(self, auth_client):
        m_order = MaterialOrderFactory(user=auth_client.user, status='PENDING')
        assert auth_client.post(f'/api/v1/quest/orders/{m_order.id}/pay-with-wallet/').status_code == 400


class TestStatusLinks:
    def test_links_point_to_what_was_paid(self, auth_client):
        club = ClubFactory()
        txn = TransactionFactory(user=auth_client.user, transaction_type='CLUB', status='COMPLETED')
        ClubSubscription.objects.create(user=auth_client.user, club=club, transaction=txn, status='active')
        body = auth_client.get('/api/v1/payments/status/', {'merchant_reference': txn.merchant_reference}).json()
        assert body['links']['clubs'] == [club.id]
        assert body['transaction_type'] == 'CLUB'
