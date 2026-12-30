"""API for reviews, back-in-stock alerts, cart coupons, booklist reminders and email preferences."""
from django.shortcuts import get_object_or_404
from rest_framework import permissions, status
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from . import cart as cart_rules
from . import coupons, engagement
from .models import BooklistReminder, Cart, Product, ProductReview, ProductVariant
from .serializers import CartSerializer, ProductReviewSerializer
from .views import lookup_by_id_or_slug


def visible_product(key):
    return lookup_by_id_or_slug(Product.objects.visible(), key)


class ReviewPage(PageNumberPagination):
    page_size = 10
    page_size_query_param = 'page_size'
    max_page_size = 50


class ProductReviewsView(APIView):
    """
    GET shop/products/{id}/reviews/?ordering=newest|highest|lowest&rating=5 : published reviews.
    POST {rating, title?, body?} : add or edit your review (customers who bought it). It waits for approval.
    DELETE : remove your review.
    """

    def get_permissions(self):
        return [permissions.AllowAny()] if self.request.method == 'GET' else [permissions.IsAuthenticated()]

    def get(self, request, pk):
        product = visible_product(pk)
        reviews = product.reviews.filter(status=ProductReview.APPROVED).select_related('user', 'order_item')
        rating = request.query_params.get('rating')
        if rating in {'1', '2', '3', '4', '5'}:
            reviews = reviews.filter(rating=int(rating))
        order = {'highest': ('-rating', '-created_at'), 'lowest': ('rating', '-created_at')}
        reviews = reviews.order_by(*order.get(request.query_params.get('ordering'), ('-created_at',)))
        pager = ReviewPage()
        page = pager.paginate_queryset(reviews, request, view=self)
        return pager.get_paginated_response(ProductReviewSerializer(page, many=True).data)

    def post(self, request, pk):
        product = visible_product(pk)
        try:
            review = engagement.save_review(request.user, product, rating=request.data.get('rating'),
                                            title=request.data.get('title'), body=request.data.get('body'))
        except engagement.EngagementError as error:
            return Response(error.as_response_data(), status=error.status)
        return Response({'review': ProductReviewSerializer(review).data,
                         'message': 'Thank you! Your review will appear once our team has checked it.'},
                        status=status.HTTP_201_CREATED)

    def delete(self, request, pk):
        product = visible_product(pk)
        deleted, _ = ProductReview.objects.filter(product=product, user=request.user).delete()
        if deleted:
            engagement.refresh_rating(product)
        return Response(status=status.HTTP_204_NO_CONTENT)


class StockAlertView(APIView):
    """POST {variant_id?} : email me when it's back. DELETE ?variant_id= : never mind."""
    permission_classes = [permissions.IsAuthenticated]

    def _target(self, request, pk, variant_id):
        product = visible_product(pk)
        variant = None
        if variant_id not in (None, '', 'null'):
            variant = get_object_or_404(ProductVariant, pk=variant_id, product=product)
        return product, variant

    def post(self, request, pk):
        product, variant = self._target(request, pk, request.data.get('variant_id'))
        try:
            engagement.request_stock_alert(request.user, product, variant)
        except engagement.EngagementError as error:
            return Response(error.as_response_data(), status=error.status)
        what = f'{product.title} in {variant.name}' if variant else product.title
        return Response({'stock_alerts': engagement.my_alerts(request.user, product),
                         'message': f"We'll email {request.user.email} when {what} is back."},
                        status=status.HTTP_201_CREATED)

    def delete(self, request, pk):
        product, variant = self._target(request, pk, request.query_params.get('variant_id'))
        engagement.cancel_stock_alert(request.user, product, variant)
        return Response({'stock_alerts': engagement.my_alerts(request.user, product)})


class CartCouponView(APIView):
    """POST {code} : apply a code to the cart. DELETE : remove it. Both return the cart."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        cart = cart_rules.get_cart(request.user)
        code = coupons.normalise(request.data.get('code'))
        try:
            coupon = coupons.find(code)
            lines = cart_rules.cart_lines(cart)
            summary = cart_rules.summarize(cart, lines)
            payable = [line for line in lines if line.state['status'] not in cart_rules.NOT_PAYABLE]
            if not payable:
                raise coupons.CouponError('Add something to your cart first.', code='empty_cart')
            coupons.evaluate(coupon, request.user, payable)
        except coupons.CouponError as error:
            return Response({'error': error.message, 'code': error.code, 'field': 'coupon'},
                            status=status.HTTP_400_BAD_REQUEST)
        Cart.objects.filter(pk=cart.pk).update(coupon_code=coupon.code)
        cart.refresh_from_db()
        data = CartSerializer(cart, context={'request': request}).data
        return Response({**data, 'message': f'{coupon.code} applied: {coupons.describe(coupon)}.'})

    def delete(self, request):
        cart = cart_rules.get_cart(request.user)
        Cart.objects.filter(pk=cart.pk).update(coupon_code='')
        cart.refresh_from_db()
        return Response(CartSerializer(cart, context={'request': request}).data)


class BooklistReminderView(APIView):
    """GET ?school= : am I signed up? POST {school, on} : remind me before each term (or stop)."""
    permission_classes = [permissions.IsAuthenticated]

    def _school(self, key):
        from edupedia.models import School
        return lookup_by_id_or_slug(School.objects.all(), key) if key else None

    def _state(self, user, school):
        term = engagement.next_term()
        return {'school': school.pk, 'on': BooklistReminder.objects.filter(user=user, school=school).exists(),
                'next_term': {'name': term.name, 'starts_on': term.starts_on} if term else None}

    def get(self, request):
        school = self._school(request.query_params.get('school'))
        if school is None:
            return Response({'error': 'Choose a school.'}, status=status.HTTP_400_BAD_REQUEST)
        return Response(self._state(request.user, school))

    def post(self, request):
        school = self._school(request.data.get('school'))
        if school is None:
            return Response({'error': 'Choose a school.'}, status=status.HTTP_400_BAD_REQUEST)
        on = request.data.get('on', True) not in (False, 'false', '0', 0)
        engagement.set_booklist_reminder(request.user, school, on)
        message = (f"Done. We'll email you two weeks before each term with {school.name}'s lists." if on
                   else f'Booklist reminders from {school.name} are off.')
        return Response({**self._state(request.user, school), 'message': message})
