from rest_framework import mixins, viewsets, permissions, status
from rest_framework.decorators import action
from rest_framework.response import Response
from django.conf import settings

from .models import Material, MaterialOrder
from .serializers import MaterialSerializer, MaterialOrderSerializer
from payments.models import InsufficientFunds
from payments.serializers import PaymentStatusSerializer
from payments.services import pay_with_wallet, settle_before_retry, start_payment

class MaterialViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Material.objects.all()
    serializer_class = MaterialSerializer
    filterset_fields = ['material_type', 'session']


# An order's price is agreed when staff approve it, so customers can't edit or delete one afterwards.
class MaterialOrderViewSet(mixins.CreateModelMixin, mixins.RetrieveModelMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = MaterialOrderSerializer

    def get_queryset(self):
        return MaterialOrder.objects.filter(user=self.request.user).order_by('-ordered_at')

    def perform_create(self, serializer):
        data = self.request.data
        school = data.get('school', {})

        serializer.save(
            user=self.request.user,
            session=data.get('session', ''),
            school_name=school.get('name', ''),
            representative=school.get('representative', ''),
            location=school.get('location', ''),
            address=school.get('address', ''),
            phone=school.get('phone', ''),
            email=school.get('email', ''),
            delivery_date=school.get('delivery_date') or None,
            levels_data=data.get('levels', []),
            total_sets=data.get('total_sets', 0),
            estimated_amount=data.get('estimated_amount', 0),
            material_id=data.get('material'),
        )

    @action(detail=True, methods=['post'], url_path='initiate-payment')
    def initiate_payment(self, request, pk=None):
        order = self.get_object()
        
        # 1. Ensure the order is ready for payment
        if order.status != 'APPROVED':
            return Response(
                {"error": "Order must be APPROVED before payment can be initiated."},
                status=status.HTTP_400_BAD_REQUEST
            )
            
        if order.estimated_amount <= 0:
             return Response(
                {"error": "Invalid estimated amount. Cannot proceed with payment."},
                status=status.HTTP_400_BAD_REQUEST
            )
            
        # 2. An earlier payment attempt may have gone through after all
        if settle_before_retry(order.transaction):
            return Response({"error": "This order has already been paid."}, status=status.HTTP_400_BAD_REQUEST)
        
        # 3. Create the transaction, link it, and open a PesaPal payment page
        def link(txn):
            order.transaction = txn
            order.save(update_fields=['transaction'])

        transaction, result = start_payment(
            user=request.user,
            amount=order.estimated_amount,
            description=f"Payment for EduQuest Order {order.reference}",
            transaction_type='QUEST',
            ref_prefix='EQ-PMT',
            link=link,
        )

        if result:
            return Response({
                "redirect_url": result.redirect_url,
                "merchant_reference": transaction.merchant_reference,
                "order_tracking_id": result.order_tracking_id,
                "order_id": order.id
            })

        return Response({"error": "Failed to initiate payment with PesaPal"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['post'], url_path='pay-with-wallet')
    def pay_with_wallet(self, request, pk=None):
        order = self.get_object()
        if order.status != 'APPROVED':
            return Response({"error": "Order must be APPROVED before payment can be initiated."},
                            status=status.HTTP_400_BAD_REQUEST)
        if order.estimated_amount <= 0:
            return Response({"error": "Invalid estimated amount. Cannot proceed with payment."},
                            status=status.HTTP_400_BAD_REQUEST)
        if settle_before_retry(order.transaction):
            return Response({"error": "This order has already been paid."}, status=status.HTTP_400_BAD_REQUEST)

        def link(txn):
            order.transaction = txn
            order.save(update_fields=['transaction'])

        try:
            txn = pay_with_wallet(
                user=request.user,
                amount=order.estimated_amount,
                description=f"Payment for EduQuest Order {order.reference}",
                transaction_type='QUEST',
                ref_prefix='EQ-WAL',
                link=link,
            )
        except InsufficientFunds:
            return Response({"error": "INSUFFICIENT_BALANCE", "detail": "Your wallet balance is too low for this order."},
                            status=status.HTTP_402_PAYMENT_REQUIRED)
        return Response(PaymentStatusSerializer(txn).data)
