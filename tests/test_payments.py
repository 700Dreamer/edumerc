from datetime import timedelta
from decimal import Decimal

import pytest

from conftest import checkout_data
from django.core.management import call_command
from django.utils import timezone
from django_q.models import Schedule

from edushop.models import Cart, CartItem, Order, OrderItem
from educlubs.club_models import ClubSubscription
from payments.models import InsufficientFunds, Transaction, Wallet, WalletEntry
from payments.services import PaymentSettler, verify_pending_payments
from tests.factories import (
    ClubFactory, CoachingSessionFactory, MaterialOrderFactory, ProductFactory,
    TransactionFactory, UserFactory,
)
from tests.pesapal_mock import STATUS_URL, add_status, add_submit

pytestmark = pytest.mark.django_db

IPN_URL = '/api/v1/ipn/handler/'


def ipn(client, txn):
    return client.get(IPN_URL, {
        'OrderTrackingId': txn.order_tracking_id,
        'OrderMerchantReference': txn.merchant_reference,
        'OrderNotificationType': 'IPNCHANGE',
    })


def age(txn, **delta):
    Transaction.objects.filter(pk=txn.pk).update(created_at=timezone.now() - timedelta(**delta))
    txn.refresh_from_db()


# ---------------------------------------------------------------------------
# Wallet ledger
# ---------------------------------------------------------------------------
class TestWallet:
    def test_credit_and_debit_keep_balance_and_ledger_in_step(self, user):
        wallet = Wallet.for_user(user)
        wallet.credit(Decimal('10000'), 'TOPUP', reference='a')
        wallet.debit(Decimal('2500'), 'PURCHASE', reference='b')
        wallet.refresh_from_db()
        assert wallet.balance == Decimal('7500')
        assert wallet.ledger_balance() == wallet.balance
        assert list(wallet.entries.values_list('balance_after', flat=True)) == [Decimal('7500'), Decimal('10000')]

    def test_debit_refuses_to_overdraw(self, user):
        wallet = Wallet.for_user(user)
        wallet.credit(Decimal('1000'), 'TOPUP')
        with pytest.raises(InsufficientFunds):
            wallet.debit(Decimal('1001'), 'PURCHASE')
        wallet.refresh_from_db()
        assert wallet.balance == Decimal('1000')
        assert wallet.entries.count() == 1

    def test_zero_amount_rejected(self, user):
        with pytest.raises(ValueError):
            Wallet.for_user(user).credit(0, 'ADJUSTMENT')

    def test_wallet_entries_endpoint(self, auth_client):
        Wallet.for_user(auth_client.user).credit(Decimal('3000'), 'TOPUP', reference='r1')
        response = auth_client.get('/api/v1/wallet/entries/')
        assert response.status_code == 200
        assert response.json()[0]['kind'] == 'TOPUP'


# ---------------------------------------------------------------------------
# Settlement through the IPN
# ---------------------------------------------------------------------------
class TestTopupSettlement:
    def test_topup_credited_once_even_if_ipn_repeats(self, api_client, pesapal):
        txn = TransactionFactory(transaction_type='TOPUP', amount=Decimal('20000'))
        for _ in range(3):
            add_status(pesapal, 'COMPLETED')
            response = ipn(api_client, txn)
            assert response.status_code == 200
            assert response.json()['status'] == 200

        txn.refresh_from_db()
        wallet = Wallet.for_user(txn.user)
        assert txn.status == 'COMPLETED'
        assert txn.settled_at is not None
        assert txn.raw_status['status_code'] == 1
        assert wallet.balance == Decimal('20000')
        assert WalletEntry.objects.filter(transaction=txn).count() == 1

    def test_topup_reversal_debits_wallet_once(self, api_client, pesapal):
        txn = TransactionFactory(transaction_type='TOPUP', amount=Decimal('5000'))
        add_status(pesapal, 'COMPLETED')
        ipn(api_client, txn)
        add_status(pesapal, 'REVERSED')
        ipn(api_client, txn)
        add_status(pesapal, 'REVERSED')
        ipn(api_client, txn)

        txn.refresh_from_db()
        assert txn.status == 'REVERSED'
        wallet = Wallet.for_user(txn.user)
        assert wallet.balance == Decimal('0')
        assert wallet.entries.filter(kind='REVERSAL').count() == 1

    def test_ipn_accepts_post_and_falls_back_to_merchant_reference(self, api_client, pesapal):
        txn = TransactionFactory(transaction_type='TOPUP', order_tracking_id=None)
        add_status(pesapal, 'COMPLETED')
        response = api_client.post(IPN_URL, {
            'OrderTrackingId': 'late-trk', 'OrderMerchantReference': txn.merchant_reference,
        }, format='json')
        txn.refresh_from_db()
        assert response.json()['status'] == 200
        assert txn.order_tracking_id == 'late-trk'
        assert txn.status == 'COMPLETED'

    def test_unknown_payment_is_acknowledged(self, api_client, pesapal):
        response = api_client.get(IPN_URL, {'OrderTrackingId': 'nope', 'OrderMerchantReference': 'nope'})
        assert response.status_code == 200
        assert len(pesapal.calls) == 0

    def test_gateway_error_asks_pesapal_to_retry(self, api_client, pesapal):
        txn = TransactionFactory(transaction_type='TOPUP')
        pesapal.add('GET', STATUS_URL, status=503)
        response = ipn(api_client, txn)
        txn.refresh_from_db()
        assert response.json()['status'] == 500
        assert txn.status == 'PENDING'
        assert txn.last_checked_at is not None


class TestStatusTransitions:
    def test_late_success_after_failure_is_applied(self, pesapal):
        txn = TransactionFactory(transaction_type='TOPUP', amount=Decimal('7000'))
        settler = PaymentSettler()
        add_status(pesapal, 'FAILED')
        assert settler.reconcile(txn).transaction.status == 'FAILED'
        add_status(pesapal, 'COMPLETED')
        outcome = settler.reconcile(txn)
        assert outcome.changed and outcome.transaction.status == 'COMPLETED'
        assert Wallet.for_user(txn.user).balance == Decimal('7000')

    def test_completed_is_not_downgraded_to_failed(self, pesapal):
        txn = TransactionFactory(transaction_type='TOPUP', status='COMPLETED')
        add_status(pesapal, 'FAILED')
        outcome = PaymentSettler().reconcile(txn)
        assert not outcome.changed
        assert outcome.transaction.status == 'COMPLETED'

    def test_invalid_while_recent_stays_pending(self, pesapal):
        txn = TransactionFactory()
        add_status(pesapal, 'INVALID')
        outcome = PaymentSettler().reconcile(txn)
        assert outcome.transaction.status == 'PENDING'
        assert outcome.transaction.raw_status['status_code'] == 0

    def test_invalid_after_expiry_closes_payment(self, pesapal):
        txn = TransactionFactory(transaction_type='SHOP')
        order = Order.objects.create(user=txn.user, transaction=txn, total_price=txn.amount)
        age(txn, hours=25)
        add_status(pesapal, 'INVALID')
        outcome = PaymentSettler().reconcile(txn)
        order.refresh_from_db()
        assert outcome.transaction.status == 'INVALID'
        assert order.status == 'CANCELLED'


# ---------------------------------------------------------------------------
# Handlers per payment type
# ---------------------------------------------------------------------------
class TestShopHandler:
    def make_order(self, user):
        product, other = ProductFactory(), ProductFactory()
        cart = Cart.objects.create(user=user)
        CartItem.objects.create(cart=cart, product=product, quantity=2)
        CartItem.objects.create(cart=cart, product=other, quantity=1)
        txn = TransactionFactory(user=user, transaction_type='SHOP')
        order = Order.objects.create(user=user, transaction=txn, total_price=txn.amount)
        OrderItem.objects.create(order=order, product=product, quantity=2, price=product.price)
        return txn, order, cart, other

    def test_paid_order_removes_only_its_items_from_cart(self, user, pesapal):
        txn, order, cart, other = self.make_order(user)
        add_status(pesapal, 'COMPLETED')
        PaymentSettler().reconcile(txn)
        order.refresh_from_db()
        assert order.status == 'PAID'
        assert list(cart.items.values_list('product_id', flat=True)) == [other.id]

    def test_failed_payment_leaves_order_unpaid_and_cart_intact(self, user, pesapal):
        txn, order, cart, _ = self.make_order(user)
        add_status(pesapal, 'FAILED')
        PaymentSettler().reconcile(txn)
        order.refresh_from_db()
        assert order.status == 'PENDING_PAYMENT'
        assert 'did not go through' in order.events.last().note
        assert cart.items.count() == 2


class TestNonShopPaymentsKeepCart:
    def test_topup_does_not_clear_cart(self, user, pesapal):
        cart = Cart.objects.create(user=user)
        CartItem.objects.create(cart=cart, product=ProductFactory(), quantity=1)
        txn = TransactionFactory(user=user, transaction_type='TOPUP')
        add_status(pesapal, 'COMPLETED')
        PaymentSettler().reconcile(txn)
        assert cart.items.count() == 1


class TestClubHandler:
    def test_completed_activates_subscription(self, user, pesapal):
        club = ClubFactory(subscription_duration_days=30)
        txn = TransactionFactory(user=user, transaction_type='CLUB')
        sub = ClubSubscription.objects.create(user=user, club=club, transaction=txn, status='pending')
        add_status(pesapal, 'COMPLETED')
        PaymentSettler().reconcile(txn)
        sub.refresh_from_db()
        assert sub.status == 'active'
        assert timedelta(days=29) < sub.expires_at - timezone.now() <= timedelta(days=30)

    def test_lifetime_club_has_no_expiry(self, user, pesapal):
        club = ClubFactory(subscription_duration_days=0)
        txn = TransactionFactory(user=user, transaction_type='CLUB')
        sub = ClubSubscription.objects.create(user=user, club=club, transaction=txn, status='pending')
        add_status(pesapal, 'COMPLETED')
        PaymentSettler().reconcile(txn)
        sub.refresh_from_db()
        assert sub.status == 'active' and sub.expires_at is None

    def test_failed_payment_keeps_subscription_pending(self, user, pesapal):
        txn = TransactionFactory(user=user, transaction_type='CLUB')
        sub = ClubSubscription.objects.create(user=user, club=ClubFactory(), transaction=txn, status='pending')
        add_status(pesapal, 'FAILED')
        PaymentSettler().reconcile(txn)
        sub.refresh_from_db()
        assert sub.status == 'pending'


class TestQuestAndCoachHandlers:
    def test_quest_order_paid(self, pesapal):
        m_order = MaterialOrderFactory()
        txn = TransactionFactory(user=m_order.user, transaction_type='QUEST')
        m_order.transaction = txn
        m_order.save()
        add_status(pesapal, 'COMPLETED')
        PaymentSettler().reconcile(txn)
        m_order.refresh_from_db()
        assert m_order.status == 'PAID'

    def test_quest_order_stays_payable_after_failure(self, pesapal):
        m_order = MaterialOrderFactory()
        txn = TransactionFactory(user=m_order.user, transaction_type='QUEST')
        m_order.transaction = txn
        m_order.save()
        add_status(pesapal, 'FAILED')
        PaymentSettler().reconcile(txn)
        m_order.refresh_from_db()
        assert m_order.status == 'APPROVED'

    def test_coach_session_paid(self, pesapal):
        session = CoachingSessionFactory()
        txn = TransactionFactory(user=session.student, transaction_type='COACH')
        session.transaction = txn
        session.save()
        add_status(pesapal, 'COMPLETED')
        PaymentSettler().reconcile(txn)
        session.refresh_from_db()
        assert session.payment_status == 'paid'

    def test_untyped_legacy_payment_uses_linked_objects(self, pesapal):
        session = CoachingSessionFactory()
        txn = TransactionFactory(user=session.student, transaction_type='ORDER')
        session.transaction = txn
        session.save()
        add_status(pesapal, 'COMPLETED')
        PaymentSettler().reconcile(txn)
        session.refresh_from_db()
        assert session.payment_status == 'paid'


# ---------------------------------------------------------------------------
# Starting payments (response shapes the frontend relies on)
# ---------------------------------------------------------------------------
class TestStartingPayments:
    def test_topup_initiation(self, auth_client, pesapal):
        add_submit(pesapal, tracking_id='trk-topup')
        response = auth_client.post('/api/v1/wallet/topup/', {'amount': '15000', 'description': 'Top up'})
        assert response.status_code == 200
        body = response.json()
        assert set(body) == {'redirect_url', 'merchant_reference', 'order_tracking_id'}
        txn = Transaction.objects.get(merchant_reference=body['merchant_reference'])
        assert txn.transaction_type == 'TOPUP' and txn.order_tracking_id == 'trk-topup'

    def test_topup_rejects_non_positive_amount(self, auth_client):
        response = auth_client.post('/api/v1/wallet/topup/', {'amount': '0', 'description': 'x'})
        assert response.status_code == 400

    def test_gateway_failure_returns_500_and_keeps_pending_payment(self, auth_client, pesapal):
        pesapal.add('POST', 'https://pay.pesapal.com/v3/api/Transactions/SubmitOrderRequest', status=500)
        response = auth_client.post('/api/v1/wallet/topup/', {'amount': '1000', 'description': 'x'})
        assert response.status_code == 500
        assert Transaction.objects.get(user=auth_client.user).status == 'PENDING'

    def test_cart_checkout_creates_shop_order(self, auth_client, pesapal, delivery):
        product = ProductFactory(price=Decimal('4000'))
        cart = Cart.objects.create(user=auth_client.user)
        CartItem.objects.create(cart=cart, product=product, quantity=3)
        add_submit(pesapal)
        response = auth_client.post('/api/v1/payments/cart_checkout/initiate/', checkout_data(delivery), format='json')
        assert response.status_code == 200
        body = response.json()
        assert body['total'] == '15000.00'  # 12,000 + 3,000 delivery
        order = Order.objects.get(pk=body['order_id'])
        assert order.transaction.transaction_type == 'SHOP'
        assert order.items.get().quantity == 3

    def test_club_join_creates_club_payment(self, auth_client, pesapal):
        club = ClubFactory()
        add_submit(pesapal, tracking_id='trk-club')
        response = auth_client.post(f'/api/v1/clubs/clubs/{club.id}/join/')
        assert response.status_code == 200, response.content
        assert set(response.json()) == {'redirect_url', 'merchant_reference', 'order_tracking_id'}
        sub = ClubSubscription.objects.get(user=auth_client.user, club=club)
        assert sub.status == 'pending' and sub.transaction.transaction_type == 'CLUB'

    def test_club_rejoin_after_cancelled_reuses_subscription_row(self, auth_client, pesapal):
        club = ClubFactory()
        old = TransactionFactory(user=auth_client.user, transaction_type='CLUB', status='FAILED')
        ClubSubscription.objects.create(user=auth_client.user, club=club, transaction=old, status='cancelled')
        add_submit(pesapal)
        response = auth_client.post(f'/api/v1/clubs/clubs/{club.id}/join/')
        assert response.status_code == 200
        sub = ClubSubscription.objects.get(user=auth_client.user, club=club)
        assert sub.status == 'pending' and sub.transaction_id != old.id

    def test_quest_payment_is_typed(self, auth_client, pesapal):
        m_order = MaterialOrderFactory(user=auth_client.user)
        add_submit(pesapal)
        response = auth_client.post(f'/api/v1/quest/orders/{m_order.id}/initiate-payment/')
        assert response.status_code == 200, response.content
        m_order.refresh_from_db()
        assert m_order.transaction.transaction_type == 'QUEST'

    def test_coach_payment_is_typed(self, auth_client, pesapal):
        session = CoachingSessionFactory(student=auth_client.user)
        add_submit(pesapal)
        response = auth_client.post(f'/api/v1/coach/sessions/initiate-payment-by-booking/{session.booking_id}/')
        assert response.status_code == 200, response.content
        session.refresh_from_db()
        assert session.transaction.transaction_type == 'COACH'


# ---------------------------------------------------------------------------
# Return page and sweep
# ---------------------------------------------------------------------------
class TestStatusEndpoint:
    def test_rechecks_and_returns_status(self, auth_client, pesapal):
        txn = TransactionFactory(user=auth_client.user, transaction_type='TOPUP')
        add_status(pesapal, 'COMPLETED')
        response = auth_client.get('/api/v1/payments/status/', {'OrderMerchantReference': txn.merchant_reference})
        assert response.status_code == 200
        assert response.json()['status'] == 'COMPLETED'
        assert Wallet.for_user(auth_client.user).balance == txn.amount

    def test_completed_payment_is_not_rechecked(self, auth_client, pesapal):
        txn = TransactionFactory(user=auth_client.user, status='COMPLETED')
        response = auth_client.get('/api/v1/payments/status/', {'merchant_reference': txn.merchant_reference})
        assert response.json()['status'] == 'COMPLETED'
        assert not any('GetTransactionStatus' in c.request.url for c in pesapal.calls)

    def test_other_users_payment_is_hidden(self, auth_client):
        txn = TransactionFactory(user=UserFactory())
        response = auth_client.get('/api/v1/payments/status/', {'merchant_reference': txn.merchant_reference})
        assert response.status_code == 404

    def test_requires_login(self, api_client):
        assert api_client.get('/api/v1/payments/status/', {'merchant_reference': 'x'}).status_code == 401


class TestSweep:
    def test_settles_missed_ipn(self, pesapal):
        txn = TransactionFactory(transaction_type='TOPUP')
        age(txn, minutes=10)
        add_status(pesapal, 'COMPLETED')
        summary = verify_pending_payments()
        txn.refresh_from_db()
        assert summary == {'checked': 1, 'changed': 1, 'errors': 0}
        assert txn.status == 'COMPLETED'

    def test_skips_very_recent_payments(self, pesapal):
        TransactionFactory()
        assert verify_pending_payments()['checked'] == 0

    def test_expires_old_payment_that_never_reached_gateway(self, pesapal):
        txn = TransactionFactory(order_tracking_id=None, transaction_type='CLUB')
        sub = ClubSubscription.objects.create(user=txn.user, club=ClubFactory(), transaction=txn, status='pending')
        age(txn, hours=30)
        verify_pending_payments()
        txn.refresh_from_db()
        sub.refresh_from_db()
        assert txn.status == 'INVALID'
        assert sub.status == 'cancelled'

    def test_schedule_command_is_idempotent(self):
        call_command('ensure_schedules')
        call_command('ensure_schedules')
        sched = Schedule.objects.get(name='payments_verify_pending')
        assert sched.func == 'payments.services.verify_pending_payments' and sched.minutes == 10
