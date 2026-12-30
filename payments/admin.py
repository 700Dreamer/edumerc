from django.contrib import admin, messages

from .models import Transaction, PesaPalIPN, Wallet, WalletEntry
from .services import PaymentSettler


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    list_display = ('merchant_reference', 'user', 'transaction_type', 'amount', 'currency', 'status', 'settled_at', 'created_at')
    list_filter = ('status', 'transaction_type', 'currency')
    search_fields = ('merchant_reference', 'order_tracking_id', 'user__username', 'user__email')
    readonly_fields = ('created_at', 'updated_at', 'settled_at', 'last_checked_at', 'raw_status')
    actions = ['recheck_with_pesapal']

    @admin.action(description='Re-check selected payments with PesaPal')
    def recheck_with_pesapal(self, request, queryset):
        settler = PaymentSettler()
        changed = errors = 0
        for txn in queryset:
            outcome = settler.reconcile(txn, source='admin')
            changed += int(outcome.changed)
            errors += int(bool(outcome.error))
        self.message_user(request, f'{queryset.count()} checked, {changed} updated, {errors} could not be checked.',
                          messages.WARNING if errors else messages.SUCCESS)


@admin.register(PesaPalIPN)
class PesaPalIPNAdmin(admin.ModelAdmin):
    list_display = ('ipn_id', 'url', 'created_at')


class WalletEntryInline(admin.TabularInline):
    model = WalletEntry
    extra = 0
    can_delete = False
    fields = ('created_at', 'kind', 'amount', 'balance_after', 'reference', 'transaction', 'note')
    readonly_fields = fields
    ordering = ('-created_at',)

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Wallet)
class WalletAdmin(admin.ModelAdmin):
    list_display = ('user', 'balance', 'currency', 'updated_at')
    search_fields = ('user__username', 'user__email')
    readonly_fields = ('user', 'balance', 'currency', 'created_at', 'updated_at')
    inlines = [WalletEntryInline]

    def has_add_permission(self, request):
        return False
