from decimal import Decimal

from rest_framework import serializers
from .models import Transaction, Wallet, WalletEntry

class WalletSerializer(serializers.ModelSerializer):
    class Meta:
        model = Wallet
        fields = ['balance', 'currency', 'updated_at']

class WalletEntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = WalletEntry
        fields = ['id', 'amount', 'kind', 'reference', 'note', 'balance_after', 'created_at']

class InitiatePaymentSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('1'))
    description = serializers.CharField(max_length=255)
    
class TransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Transaction
        exclude = ['raw_status']

class PaymentStatusSerializer(serializers.ModelSerializer):
    order_ids = serializers.SerializerMethodField()
    links = serializers.SerializerMethodField()

    class Meta:
        model = Transaction
        fields = [
            'merchant_reference', 'order_tracking_id', 'transaction_type', 'status',
            'amount', 'currency', 'description', 'payment_method', 'settled_at',
            'created_at', 'order_ids', 'links',
        ]

    def get_order_ids(self, obj):
        return list(obj.orders.values_list('id', flat=True))

    def get_links(self, obj):
        """What the payment was for, so the client can send the user to the right page."""
        return {
            'orders': list(obj.orders.values_list('id', flat=True)),
            'order_codes': list(obj.shop_orders.values_list('code', flat=True))
            or list(obj.orders.values_list('code', flat=True)),
            'clubs': list(obj.club_subscriptions.values_list('club_id', flat=True)),
            'quest_orders': list(obj.material_orders.values_list('id', flat=True)),
            'bookings': list(obj.coaching_sessions.values_list('booking_id', flat=True)),
        }

class CartCheckoutSerializer(serializers.Serializer):
    """Serializer for cart checkout payment"""
    subtotal = serializers.DecimalField(max_digits=12, decimal_places=2)
    products = serializers.ListField(
        child=serializers.DictField(),
        help_text="Array of products with id, quantity, and price"
    )
    description = serializers.CharField(max_length=255, default="Cart Checkout")
