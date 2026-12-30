import logging

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.http import HttpResponse
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response

from .models import Transaction, Wallet
from .serializers import (
    InitiatePaymentSerializer, TransactionSerializer, WalletSerializer,
    PaymentStatusSerializer, WalletEntrySerializer,
)
from .receipts import receipt_filename, render_receipt_pdf
from .services import PaymentSettler, start_payment

logger = logging.getLogger(__name__)

GATEWAY_ERROR = "Failed to initiate payment with PesaPal"


class PaymentViewSet(viewsets.ViewSet):
    permission_classes = [IsAuthenticated]

    def list(self, request):
        """List current user's transactions"""
        transactions = Transaction.objects.filter(user=request.user).order_by('-created_at')
        serializer = TransactionSerializer(transactions, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['post'], url_path='initiate')
    def initiate(self, request):
        serializer = InitiatePaymentSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=400)

        txn, result = start_payment(
            user=request.user,
            amount=serializer.validated_data['amount'],
            description=serializer.validated_data['description'],
            transaction_type='ORDER',
            ref_prefix='EDM',
        )
        if not result:
            return Response({"error": GATEWAY_ERROR}, status=500)
        return Response({
            "redirect_url": result.redirect_url,
            "merchant_reference": txn.merchant_reference,
            "order_tracking_id": result.order_tracking_id,
        })

    @action(detail=False, methods=['post'], url_path='cart_checkout/initiate')
    def cart_checkout_initiate(self, request):
        """Older checkout address; same as POST /api/v1/shop/checkout/."""
        from edushop.views import CheckoutView
        response = CheckoutView().post(request)
        if response.status_code == 201:
            response.status_code = 200
        return response

    @action(detail=False, methods=['get'], url_path='status')
    def payment_status(self, request):
        """
        Used by the page PesaPal sends the customer back to. Re-checks the
        payment with PesaPal (through the settler) and returns its status.
        Accepts ?merchant_reference= or PesaPal's own OrderMerchantReference /
        OrderTrackingId parameters.
        """
        params = request.query_params
        ref = params.get('merchant_reference') or params.get('OrderMerchantReference')
        tracking_id = params.get('order_tracking_id') or params.get('OrderTrackingId')
        if not ref and not tracking_id:
            return Response({"error": "merchant_reference is required"}, status=400)

        lookup = Q(merchant_reference=ref) if ref else Q(order_tracking_id=tracking_id)
        txn = Transaction.objects.filter(lookup, user=request.user).first()
        if txn is None:
            return Response({"error": "Payment not found"}, status=404)

        if txn.status != 'COMPLETED' and txn.status != 'REVERSED':
            txn = PaymentSettler().reconcile(txn, source='return_page').transaction

        return Response(PaymentStatusSerializer(txn).data)


    @action(detail=False, methods=['get'], url_path='receipt')
    def receipt(self, request):
        """PDF receipt for one of the user's completed payments."""
        ref = request.query_params.get('merchant_reference')
        txn_id = request.query_params.get('transaction')
        txn = None
        if ref:
            txn = Transaction.objects.filter(merchant_reference=ref, user=request.user).first()
        elif txn_id:
            try:
                txn = Transaction.objects.filter(pk=txn_id, user=request.user).first()
            except ValidationError:
                txn = None
        if txn is None:
            return Response({"error": "Payment not found"}, status=404)
        if txn.status != 'COMPLETED':
            return Response({"error": "A receipt is only available for completed payments."}, status=400)
        response = HttpResponse(render_receipt_pdf(txn), content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{receipt_filename(txn)}"'
        return response


class PesaPalIPNViewSet(viewsets.ViewSet):
    """PesaPal calls this when a payment's status changes."""
    permission_classes = [AllowAny]
    authentication_classes = []

    @action(detail=False, methods=['get', 'post'], url_path='handler')
    def handler(self, request):
        data = request.query_params if request.method == 'GET' else (request.data or request.query_params)
        tracking_id = data.get('OrderTrackingId')
        merchant_ref = data.get('OrderMerchantReference')
        notification_type = data.get('OrderNotificationType', 'IPNCHANGE')

        ack = {
            "orderNotificationType": notification_type,
            "orderTrackingId": tracking_id,
            "orderMerchantReference": merchant_ref,
            "status": 200,
        }

        txn = None
        if tracking_id:
            txn = Transaction.objects.filter(order_tracking_id=tracking_id).first()
        if txn is None and merchant_ref:
            txn = Transaction.objects.filter(merchant_reference=merchant_ref).first()
            if txn and not txn.order_tracking_id and tracking_id:
                txn.order_tracking_id = tracking_id
                txn.save(update_fields=['order_tracking_id', 'updated_at'])

        if txn is None:
            logger.error("IPN for unknown payment: tracking=%s ref=%s", tracking_id, merchant_ref)
            return Response(ack)

        outcome = PaymentSettler().reconcile(txn, source='ipn')
        if outcome.error:
            ack["status"] = 500
        return Response(ack)


class WalletViewSet(viewsets.ViewSet):
    permission_classes = [IsAuthenticated]

    def list(self, request):
        """Get current user's wallet info"""
        wallet = Wallet.for_user(request.user)
        return Response(WalletSerializer(wallet).data)

    @action(detail=False, methods=['get'])
    def entries(self, request):
        wallet = Wallet.for_user(request.user)
        return Response(WalletEntrySerializer(wallet.entries.all()[:100], many=True).data)

    @action(detail=False, methods=['post'])
    def topup(self, request):
        """Initiate wallet top-up"""
        serializer = InitiatePaymentSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=400)

        txn, result = start_payment(
            user=request.user,
            amount=serializer.validated_data['amount'],
            description=serializer.validated_data.get('description') or f"Wallet Top-up for {request.user.username}",
            transaction_type='TOPUP',
            ref_prefix='WTU',
        )
        if not result:
            return Response({"error": "Failed to initiate top-up with PesaPal"}, status=500)
        return Response({
            "redirect_url": result.redirect_url,
            "merchant_reference": txn.merchant_reference,
            "order_tracking_id": result.order_tracking_id,
        })
