from django.db import migrations
from django.db.models import F


def forwards(apps, schema_editor):
    Transaction = apps.get_model('payments', 'Transaction')
    Wallet = apps.get_model('payments', 'Wallet')
    WalletEntry = apps.get_model('payments', 'WalletEntry')

    untyped = Transaction.objects.filter(transaction_type='ORDER')
    untyped.filter(orders__isnull=False).update(transaction_type='SHOP')
    untyped.filter(material_orders__isnull=False).update(transaction_type='QUEST')
    untyped.filter(coaching_sessions__isnull=False).update(transaction_type='COACH')
    untyped.filter(club_subscriptions__isnull=False).update(transaction_type='CLUB')

    Transaction.objects.filter(status='COMPLETED', settled_at__isnull=True).update(settled_at=F('updated_at'))

    # Existing balances become the first ledger entry of each wallet.
    for wallet in Wallet.objects.exclude(balance=0):
        if not WalletEntry.objects.filter(wallet=wallet).exists():
            WalletEntry.objects.create(
                wallet=wallet, amount=wallet.balance, kind='ADJUSTMENT',
                reference='OPENING-BALANCE', note='Balance before the wallet ledger',
                balance_after=wallet.balance,
            )


class Migration(migrations.Migration):

    dependencies = [
        ('payments', '0006_ledger_and_settlement'),
        ('edushop', '0004_alter_order_status'),
        ('eduquest', '0005_materialorder_expected_delivery_date_and_more'),
        ('educlubs', '0006_club_price_club_subscription_duration_days_and_more'),
        ('educoach', '0005_coachingsession_payment_status_and_more'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
