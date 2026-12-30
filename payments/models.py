from decimal import Decimal

from django.db import models, transaction as db_transaction
from django.db.models import Sum
from django.conf import settings
import uuid

class Transaction(models.Model):
    STATUS_CHOICES = (
        ('PENDING', 'Pending'),
        ('COMPLETED', 'Completed'),
        ('FAILED', 'Failed'),
        ('REVERSED', 'Reversed'),
        ('INVALID', 'Invalid'),
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='transactions')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default='UGX')
    description = models.CharField(max_length=255)
    
    # PesaPal specific tracking
    order_tracking_id = models.CharField(max_length=255, unique=True, null=True, blank=True)
    merchant_reference = models.CharField(max_length=255, unique=True)
    
    TRANSACTION_TYPE_CHOICES = (
        ('SHOP', 'Shop Order'),
        ('CLUB', 'Club Subscription'),
        ('QUEST', 'EduQuest Order'),
        ('COACH', 'Coaching Session'),
        ('TOPUP', 'Wallet Top-up'),
        ('ORDER', 'Other Payment'),
    )
    transaction_type = models.CharField(max_length=10, choices=TRANSACTION_TYPE_CHOICES, default='ORDER')
    
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING')
    payment_method = models.CharField(max_length=50, null=True, blank=True)

    # Last status payload received from the gateway, kept for support and audits.
    raw_status = models.JSONField(default=dict, blank=True)
    settled_at = models.DateTimeField(null=True, blank=True, help_text="When the payment was first confirmed as completed.")
    last_checked_at = models.DateTimeField(null=True, blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    FINAL_STATUSES = ('COMPLETED', 'FAILED', 'REVERSED', 'INVALID')

    class Meta:
        indexes = [models.Index(fields=['status', 'created_at'])]

    def __str__(self):
        return f"{self.merchant_reference} - {self.status}"

class PesaPalIPN(models.Model):
    ipn_id = models.CharField(max_length=255, unique=True)
    url = models.URLField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"IPN: {self.ipn_id} ({self.url})"

class Withdrawal(models.Model):
    STATUS_CHOICES = (
        ('PENDING', 'Pending'),
        ('COMPLETED', 'Completed'),
        ('FAILED', 'Failed'),
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='withdrawals')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Withdrawal - {self.user.username} - {self.amount}"

class InsufficientFunds(Exception):
    pass


class Wallet(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='wallet')
    # Running total of the wallet's entries; only changed through credit()/debit().
    balance = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)
    currency = models.CharField(max_length=3, default='UGX')
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Wallet - {self.user.username} - {self.balance} {self.currency}"

    @classmethod
    def for_user(cls, user):
        wallet, _ = cls.objects.get_or_create(user=user)
        return wallet

    def credit(self, amount, kind, reference='', transaction=None, note=''):
        return self._post(Decimal(amount), kind, reference, transaction, note)

    def debit(self, amount, kind, reference='', transaction=None, note='', allow_negative=False):
        return self._post(-Decimal(amount), kind, reference, transaction, note, allow_negative)

    def _post(self, amount, kind, reference, transaction, note, allow_negative=False):
        if amount == 0:
            raise ValueError('Amount must not be zero')
        with db_transaction.atomic():
            wallet = Wallet.objects.select_for_update().get(pk=self.pk)
            new_balance = wallet.balance + amount
            if new_balance < 0 and not allow_negative:
                raise InsufficientFunds(f'Balance {wallet.balance} is less than {-amount}')
            wallet.balance = new_balance
            wallet.save(update_fields=['balance', 'updated_at'])
            entry = WalletEntry.objects.create(
                wallet=wallet, amount=amount, kind=kind, reference=reference,
                transaction=transaction, note=note, balance_after=new_balance,
            )
        self.balance = new_balance
        return entry

    def ledger_balance(self):
        return self.entries.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')


class WalletEntry(models.Model):
    KIND_CHOICES = (
        ('TOPUP', 'Top-up'),
        ('PURCHASE', 'Purchase'),
        ('REFUND', 'Refund'),
        ('REVERSAL', 'Payment reversal'),
        ('ADJUSTMENT', 'Adjustment'),
    )
    wallet = models.ForeignKey(Wallet, on_delete=models.PROTECT, related_name='entries')
    amount = models.DecimalField(max_digits=12, decimal_places=2, help_text="Positive for credits, negative for debits.")
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    reference = models.CharField(max_length=255, blank=True)
    transaction = models.ForeignKey(Transaction, on_delete=models.PROTECT, null=True, blank=True, related_name='wallet_entries')
    note = models.CharField(max_length=255, blank=True)
    balance_after = models.DecimalField(max_digits=12, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        verbose_name_plural = 'Wallet entries'
        constraints = [
            # A gateway payment can be credited (or reversed) at most once.
            models.UniqueConstraint(
                fields=['transaction', 'kind'],
                condition=models.Q(transaction__isnull=False),
                name='unique_wallet_entry_per_transaction_kind',
            ),
        ]

    def __str__(self):
        return f"{self.kind} {self.amount} ({self.wallet.user.username})"
