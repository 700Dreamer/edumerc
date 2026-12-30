from decimal import Decimal, InvalidOperation

from django.db.models import Count, F, Max, Min, Q, Sum
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from payments.services import settle_before_retry

from . import cart as cart_rules
from . import checkout
from . import orders as order_service
from .models import Address, Bundle, CartItem, Category, Level, Order, Product, Subject, Wishlist
from . import library, links
from .models import Booklist, LibraryItem
from .serializers import (
    AddressSerializer, BooklistDetailSerializer, BooklistSerializer, BundleSerializer, CartSerializer,
    CategorySerializer, ClubProductSerializer, LevelSerializer, LibraryItemSerializer, OrderDetailSerializer,
    OrderSerializer, ProductDetailSerializer, ProductSerializer, ProductWriteSerializer, SubjectSerializer,
    WishlistSerializer,
)

# Orders in these states count as sold (for "popular" ordering)
PAID_ORDER_STATUSES = Order.PAID_STATES


class IsStaffOrReadOnly(permissions.BasePermission):
    """Anyone can read the catalogue; only staff can change it."""

    def has_permission(self, request, view):
        return request.method in permissions.SAFE_METHODS or bool(request.user and request.user.is_staff)


class OptionalPagination(PageNumberPagination):
    """Paginates only when ?page or ?page_size is given, so plain list callers keep working."""
    page_size = 24
    page_size_query_param = 'page_size'
    max_page_size = 100

    def paginate_queryset(self, queryset, request, view=None):
        if 'page' not in request.query_params and 'page_size' not in request.query_params:
            return None
        return super().paginate_queryset(queryset, request, view)


def find_school(value):
    from edupedia.models import School
    value = str(value)
    return School.objects.filter(**({'pk': int(value)} if value.isdigit() else {'slug': value})).first()


def lookup_by_id_or_slug(queryset, value):
    if str(value).isdigit():
        return get_object_or_404(queryset, pk=int(value))
    return get_object_or_404(queryset, slug=value)


class CategoryViewSet(viewsets.ModelViewSet):
    serializer_class = CategorySerializer
    permission_classes = [IsStaffOrReadOnly]

    def get_queryset(self):
        queryset = Category.objects.all()
        if self.action in ('list', 'retrieve', 'products'):
            queryset = queryset.filter(is_active=True)
        return queryset.annotate(product_count=Count(
            'products', filter=Q(products__is_active=True), distinct=True,
        ))

    def get_object(self):
        obj = lookup_by_id_or_slug(self.get_queryset(), self.kwargs['pk'])
        self.check_object_permissions(self.request, obj)
        return obj

    def get_serializer_context(self):
        context = super().get_serializer_context()
        children = {}
        for category in Category.objects.filter(is_active=True, parent__isnull=False):
            children.setdefault(category.parent_id, []).append(category)
        context['children_map'] = children
        context['nested'] = self.request.query_params.get('tree') in ('1', 'true')
        return context

    def list(self, request, *args, **kwargs):
        queryset = self.get_queryset()
        if request.query_params.get('tree') in ('1', 'true'):
            queryset = queryset.filter(parent__isnull=True)
        return Response(self.get_serializer(queryset, many=True).data)

    @action(detail=True, methods=['get'])
    def products(self, request, pk=None):
        """GET /shop/categories/{id or slug}/products/ — products in this category and the ones below it"""
        category = self.get_object()
        queryset = ProductViewSet.base_queryset().filter(category_id__in=category.descendant_ids())
        return self._product_list(request, queryset)

    def _product_list(self, request, queryset):
        paginator = OptionalPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        serializer = ProductSerializer(page if page is not None else queryset, many=True,
                                       context={'request': request})
        return paginator.get_paginated_response(serializer.data) if page is not None else Response(serializer.data)


ORDERING = {
    'newest': ('-created_at', '-id'),
    'oldest': ('created_at', 'id'),
    'price': ('price', 'id'),
    '-price': ('-price', '-id'),
    'title': ('title', 'id'),
    '-title': ('-title', '-id'),
    'popular': ('-_sold', '-created_at'),
    'rating': ('-rating_avg', '-rating_count', '-created_at'),
    'featured': ('-is_featured', '-created_at'),
}
TRUTHY = ('1', 'true', 'yes')


class ProductViewSet(viewsets.ModelViewSet):
    """
    Catalogue. Filters (all optional, combinable):
    q / search, category (id or slug, includes sub-categories), kind (physical|digital),
    level (codes, comma separated), subject (slugs or ids, comma separated), min_price,
    max_price, in_stock=1, on_sale=1, featured=1, ordering (newest, price, -price, title,
    -title, popular, featured). Paginated when ?page or ?page_size is given.
    """
    permission_classes = [IsStaffOrReadOnly]
    pagination_class = OptionalPagination

    @staticmethod
    def base_queryset():
        return (Product.objects.visible().select_related('category')
                .prefetch_related('levels', 'subjects', 'variants'))

    def get_queryset(self):
        if self.action not in ('list', 'retrieve', 'facets', 'related'):
            return Product.objects.all()
        queryset = self.base_queryset()
        if self.action == 'retrieve':
            return queryset.prefetch_related('images').select_related('category__parent')
        if self.action == 'list':
            queryset = self.filter_products(queryset, self.request.query_params)
        return queryset

    def get_serializer_class(self):
        if self.action in ('create', 'update', 'partial_update'):
            return ProductWriteSerializer
        if self.action == 'retrieve':
            return ProductDetailSerializer
        return ProductSerializer

    def get_object(self):
        obj = lookup_by_id_or_slug(self.get_queryset(), self.kwargs['pk'])
        self.check_object_permissions(self.request, obj)
        return obj

    @classmethod
    def filter_products(cls, queryset, params, skip=()):
        q = (params.get('q') or params.get('search') or '').strip()
        if q:
            queryset = queryset.filter(
                Q(title__icontains=q) | Q(author__icontains=q) | Q(sku__iexact=q)
                | Q(short_description__icontains=q) | Q(description__icontains=q)
                | Q(subjects__name__icontains=q) | Q(category__name__icontains=q)
            ).distinct()

        category = params.get('category')
        if category and 'category' not in skip:
            found = Category.objects.filter(pk=int(category)).first() if category.isdigit() \
                else Category.objects.filter(slug=category).first()
            queryset = queryset.filter(category_id__in=found.descendant_ids()) if found else queryset.none()

        kind = (params.get('kind') or '').upper()
        if kind in (Product.KIND_PHYSICAL, Product.KIND_DIGITAL) and 'kind' not in skip:
            queryset = queryset.filter(kind=kind)

        levels = [v.strip() for v in (params.get('level') or '').split(',') if v.strip()]
        if levels and 'level' not in skip:
            queryset = queryset.filter(levels__code__in=levels).distinct()

        subjects = [v.strip() for v in (params.get('subject') or '').split(',') if v.strip()]
        if subjects and 'subject' not in skip:
            ids = [int(v) for v in subjects if v.isdigit()]
            slugs = [v for v in subjects if not v.isdigit()]
            queryset = queryset.filter(Q(subjects__id__in=ids) | Q(subjects__slug__in=slugs)).distinct()

        for name, lookup in (('min_price', 'price__gte'), ('max_price', 'price__lte')):
            value = params.get(name)
            if value and 'price' not in skip:
                try:
                    queryset = queryset.filter(**{lookup: Decimal(value)})
                except InvalidOperation:
                    pass

        if params.get('in_stock') in TRUTHY:
            queryset = queryset.annotate(
                _active_variants=Count('variants', filter=Q(variants__is_active=True), distinct=True),
                _variants_in_stock=Count('variants', filter=Q(variants__is_active=True, variants__stock__gt=0),
                                         distinct=True),
            ).filter(
                Q(track_stock=False) | Q(_active_variants=0, stock__gt=0) | Q(_variants_in_stock__gt=0)
            )
        club = params.get('club')
        if club and str(club).isdigit():
            from educlubs.models import Club
            found = Club.objects.select_related('level', 'subject').filter(pk=int(club)).first()
            queryset = queryset.filter(pk__in=links.club_product_ids(found)) if found else queryset.none()

        school = params.get('school')
        if school:
            found = find_school(school)
            queryset = queryset.filter(links.school_product_filter(found)).distinct() if found else queryset.none()

        if params.get('on_sale') in TRUTHY:
            queryset = queryset.filter(compare_at_price__gt=F('price'))
        if params.get('featured') in TRUTHY:
            queryset = queryset.filter(is_featured=True)

        ordering = ORDERING.get(params.get('ordering') or 'newest', ORDERING['newest'])
        if ordering[0] == '-_sold':
            queryset = queryset.annotate(_sold=Coalesce(Sum(
                'orderitem__quantity', filter=Q(orderitem__order__status__in=PAID_ORDER_STATUSES)), 0))
        return queryset.order_by(*ordering)

    @action(detail=False, methods=['get'])
    def facets(self, request):
        """
        GET /shop/products/facets/ — counts for the filter sidebar, for the products that
        match the other filters given (the same query string as the list).
        """
        params = request.query_params
        base = self.base_queryset()

        def ids_for(skip):
            return self.filter_products(base, params, skip=skip).order_by().values('pk')

        category_counts = dict(
            Product.objects.filter(pk__in=ids_for({'category'})).order_by()
            .values_list('category').annotate(n=Count('pk'))
        )
        categories = []
        for category in Category.objects.filter(is_active=True):
            total = sum(category_counts.get(pk, 0) for pk in category.descendant_ids())
            if total:
                categories.append({'id': category.pk, 'name': category.name, 'slug': category.slug,
                                   'parent': category.parent_id, 'count': total})

        levels = [
            {'code': lv.code, 'name': lv.name, 'stage': lv.stage, 'count': lv.n}
            for lv in Level.objects.annotate(n=Count('products', filter=Q(products__in=ids_for({'level'})),
                                                     distinct=True)).filter(n__gt=0)
        ]
        subjects = [
            {'id': sub.pk, 'name': sub.name, 'slug': sub.slug, 'count': sub.n}
            for sub in Subject.objects.annotate(n=Count('products', filter=Q(products__in=ids_for({'subject'})),
                                                        distinct=True)).filter(n__gt=0)
        ]
        kinds = dict(Product.objects.filter(pk__in=ids_for({'kind'})).order_by()
                     .values_list('kind').annotate(n=Count('pk')))
        prices = Product.objects.filter(pk__in=ids_for({'price'})).aggregate(min=Min('price'), max=Max('price'))
        return Response({
            'categories': categories,
            'levels': levels,
            'subjects': subjects,
            'kinds': [{'value': k, 'label': label, 'count': kinds.get(k, 0)}
                      for k, label in (('PHYSICAL', 'Physical items'), ('DIGITAL', 'Digital downloads'))],
            'price': prices,
            'total': self.filter_products(base, params).count(),
        })

    @action(detail=True, methods=['get'])
    def related(self, request, pk=None):
        """GET /shop/products/{id or slug}/related/ — up to 8 similar products"""
        product = self.get_object()
        level_ids = set(product.levels.values_list('pk', flat=True))
        subject_ids = set(product.subjects.values_list('pk', flat=True))
        candidates = list(
            self.base_queryset().exclude(pk=product.pk)
            .filter(Q(category=product.category) | Q(subjects__in=subject_ids) | Q(levels__in=level_ids))
            .distinct()[:60]
        )

        def score(other):
            shared_subjects = len(subject_ids & {s.pk for s in other.subjects.all()})
            shared_levels = len(level_ids & {lv.pk for lv in other.levels.all()})
            return (shared_subjects * 2 + shared_levels + (other.category_id == product.category_id),
                    other.is_featured, other.created_at)

        candidates.sort(key=score, reverse=True)
        return Response(ProductSerializer(candidates[:8], many=True, context={'request': request}).data)


class LevelViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Level.objects.all()
    serializer_class = LevelSerializer
    pagination_class = None


class SubjectViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Subject.objects.all()
    serializer_class = SubjectSerializer
    pagination_class = None


class CartView(APIView):
    """GET the cart with totals and warnings; DELETE empties it."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        return Response(cart_response(request))

    def delete(self, request):
        cart_rules.clear(cart_rules.get_cart(request.user))
        return Response(cart_response(request))


class CartItemsView(APIView):
    """POST {product_id, variant_id?, quantity} adds to the cart (merging with the same product and size)."""
    permission_classes = [permissions.IsAuthenticated]
    success_status = status.HTTP_201_CREATED

    def post(self, request):
        try:
            _, item = cart_rules.add_item(request.user, request.data.get('product_id'),
                                          request.data.get('variant_id'), request.data.get('quantity', 1))
        except cart_rules.CartError as error:
            return Response(error.as_response_data(), status=error.status)
        return Response({**cart_response(request), 'added_item': item.pk}, status=self.success_status)


class LegacyAddItemView(CartItemsView):
    """Older add-to-cart address; answers 200 as it always did."""
    success_status = status.HTTP_200_OK


class CartItemView(APIView):
    """PATCH {quantity} changes a line; DELETE removes it."""
    permission_classes = [permissions.IsAuthenticated]

    def get_item(self, request, pk):
        return get_object_or_404(CartItem.objects.select_related('product__category', 'variant'),
                                 pk=pk, cart__user=request.user)

    def patch(self, request, pk):
        item = self.get_item(request, pk)
        try:
            cart_rules.set_quantity(item, request.data.get('quantity'))
        except cart_rules.CartError as error:
            return Response(error.as_response_data(), status=error.status)
        return Response(cart_response(request))

    put = patch

    def delete(self, request, pk):
        cart_rules.remove_item(self.get_item(request, pk))
        return Response(cart_response(request))


class CartAcceptPricesView(APIView):
    """The customer has seen the new prices; clears the price-change warnings."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        cart_rules.accept_prices(cart_rules.get_cart(request.user))
        return Response(cart_response(request))


def cart_response(request):
    cart = cart_rules.get_cart(request.user)
    return CartSerializer(cart, context={'request': request}).data


GATEWAY_ERROR = ('We could not reach the payment service. Your order is saved: '
                 'open it from My Orders and press "Pay now" to try again.')


def payment_response(order, result, status_code=200):
    """What the frontend needs after placing or paying an order."""
    data = {
        'order_id': order.id,
        'order_code': order.code,
        'status': order.status,
        'total': f'{order.total_price:.2f}',
        'wallet_applied': f'{order.wallet_applied:.2f}',
        'amount_due': f'{order.amount_due:.2f}',
        'redirect_url': None,
        'merchant_reference': order.transaction.merchant_reference if order.transaction else None,
    }
    if result is not None:
        data.update(redirect_url=result.redirect_url, order_tracking_id=result.order_tracking_id)
    elif order.status == Order.PENDING_PAYMENT:
        return Response({**data, 'error': GATEWAY_ERROR, 'code': 'gateway_unavailable'}, status=502)
    return Response(data, status=status_code)


class CheckoutOptionsView(APIView):
    """Everything the checkout page needs: delivery choices, saved addresses, wallet, totals."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        quote = checkout.build_quote(request.user, {})
        pending = checkout.pending_order_for(request.user)
        return Response({
            **checkout.delivery_options(request.user, quote['subtotal']),
            'addresses': AddressSerializer(Address.objects.filter(user=request.user).select_related('zone'),
                                           many=True).data,
            'delivery_needed': quote['delivery_needed'],
            'wallet_balance': f"{quote['wallet_balance']:.2f}",
            'subtotal': f"{quote['subtotal']:.2f}",
            'pending_order': {'code': pending.code, 'total': f'{pending.total_price:.2f}',
                              'created_at': pending.created_at} if pending else None,
        })


class CheckoutQuoteView(APIView):
    """POST the checkout choices; returns the priced breakdown. Changes nothing."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        return Response(checkout.quote_response(checkout.build_quote(request.user, request.data)))


class CheckoutView(APIView):
    """
    POST {delivery_method, address_id | address{...} | pickup_point_id | school_id + learner_name + learner_class,
    contact_phone, notes, use_wallet, expected_total}: places the order and starts its payment.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        try:
            order, result = checkout.place_order(request.user, request.data)
        except checkout.CheckoutError as error:
            return Response(error.as_response_data(), status=error.status)
        return payment_response(order, result, status.HTTP_201_CREATED)


class AddressViewSet(viewsets.ModelViewSet):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = AddressSerializer

    def get_queryset(self):
        return Address.objects.filter(user=self.request.user).select_related('zone')

    def perform_create(self, serializer):
        first = not Address.objects.filter(user=self.request.user).exists()
        if serializer.validated_data.get('is_default') or first:
            Address.objects.filter(user=self.request.user).update(is_default=False)
            serializer.save(user=self.request.user, is_default=True)
        else:
            serializer.save(user=self.request.user)

    def perform_update(self, serializer):
        if serializer.validated_data.get('is_default'):
            Address.objects.filter(user=self.request.user).exclude(pk=serializer.instance.pk) \
                .update(is_default=False)
        serializer.save()


class OrderViewSet(viewsets.ReadOnlyModelViewSet):
    """The customer's orders, by code (ids still work)."""
    permission_classes = [permissions.IsAuthenticated]
    lookup_value_regex = '[^/]+'

    def get_queryset(self):
        qs = Order.objects.filter(user=self.request.user).select_related('transaction') \
            .prefetch_related('items__product__variants', 'refunds')
        if self.action in ('retrieve', 'refund_request'):
            qs = qs.prefetch_related('events', 'payment_attempts', 'refunds__items')
        return qs

    def get_serializer_class(self):
        return OrderDetailSerializer if self.action == 'retrieve' else OrderSerializer

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if self.action in ('retrieve', 'refund_request') and self.request.user.is_authenticated:
            context['library'] = dict(LibraryItem.objects.filter(user=self.request.user, revoked_at__isnull=True)
                                      .values_list('product_id', 'pk'))
        return context

    def get_object(self):
        value = self.kwargs['pk']
        lookup = {'pk': value} if str(value).isdigit() else {'code__iexact': value}
        return get_object_or_404(self.get_queryset(), **lookup)

    @action(detail=True, methods=['post'])
    def pay(self, request, pk=None):
        """Start (or restart) payment for an unpaid order. {use_wallet} optional."""
        try:
            order, result = checkout.pay_order(self.get_object(), use_wallet=bool(request.data.get('use_wallet')))
        except checkout.CheckoutError as error:
            return Response(error.as_response_data(), status=error.status)
        return payment_response(order, result)

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        order = self.get_object()
        if order.status != Order.PENDING_PAYMENT:
            return Response({'error': 'Only orders awaiting payment can be cancelled. For a paid order, '
                                      'please contact us.', 'code': 'not_cancellable'}, status=400)
        if settle_before_retry(order.transaction):
            return Response({'error': 'This order has just been paid, so it can no longer be cancelled.',
                             'code': 'already_paid'}, status=400)
        order_service.cancel_unpaid(order, reason='Cancelled by the customer.', actor=request.user,
                                    actor_type='customer')
        return Response(OrderDetailSerializer(self.get_object(), context={'request': request}).data)

    @action(detail=True, methods=['post'], url_path='refund-request')
    def refund_request(self, request, pk=None):
        """Ask for a refund: {items: [{item, quantity}], reason, details}. Staff decide."""
        from . import refunds
        try:
            refunds.request_refund(self.get_object(), lines=request.data.get('items') or [],
                                   reason=request.data.get('reason', ''), details=request.data.get('details') or '')
        except order_service.OrderError as error:
            return Response(error.as_response_data(), status=error.status)
        return Response(OrderDetailSerializer(self.get_object(), context=self.get_serializer_context()).data,
                        status=201)

    @action(detail=True, methods=['post'])
    def reorder(self, request, pk=None):
        """Put this order's items back in the cart."""
        skipped = checkout.reorder(request.user, self.get_object())
        return Response({'cart': cart_response(request), 'skipped': skipped})


class BundleViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Bundle.objects.all()
    serializer_class = BundleSerializer

class WishlistViewSet(viewsets.GenericViewSet):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = WishlistSerializer

    def get_wishlist(self):
        wishlist, _ = Wishlist.objects.get_or_create(user=self.request.user)
        return wishlist

    def list(self, request):
        return Response(WishlistSerializer(self.get_wishlist(), context={'request': request}).data)

    @action(detail=False, methods=['post'])
    def toggle(self, request):
        wishlist = self.get_wishlist()
        product_id = request.data.get('product_id')
        product = Product.objects.filter(pk=product_id).first() if str(product_id or '').isdigit() else None
        if product is None:
            return Response({"error": "Product not found"}, status=400)
        if wishlist.products.filter(pk=product.pk).exists():
            wishlist.products.remove(product)
            message, saved = "Removed from wishlist", False
        elif Product.objects.visible().filter(pk=product.pk).exists():
            wishlist.products.add(product)
            message, saved = "Added to wishlist", True
        else:
            return Response({"error": "Product not found"}, status=400)
        Wishlist.objects.filter(pk=wishlist.pk).update(updated_at=timezone.now())
        return Response({
            "message": message,
            "saved": saved,
            "wishlist": WishlistSerializer(wishlist, context={'request': request}).data,
        })

    @action(detail=False, methods=['post'])
    def toggle_item(self, request):
        return self.toggle(request)


class LibraryViewSet(viewsets.ReadOnlyModelViewSet):
    """GET shop/library/ — downloads the customer owns; POST shop/library/{id}/download/ — a short-lived link."""
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = LibraryItemSerializer
    pagination_class = None

    def get_queryset(self):
        return LibraryItem.objects.filter(user=self.request.user) \
            .select_related('product__category', 'order_item__order')

    @action(detail=True, methods=['post'])
    def download(self, request, pk=None):
        try:
            link = library.issue_link(self.get_object(), request.build_absolute_uri)
        except library.DownloadError as error:
            return Response({'error': error.message, 'code': error.code}, status=error.status)
        return Response(link)


class DownloadFileView(APIView):
    """
    GET shop/files/{token}/ — streams a download. The token itself is the permission
    (signed, tied to the library entry, valid for a few minutes), so the browser can
    open it directly without an auth header.
    """
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def get(self, request, token):
        from django.http import FileResponse, HttpResponse
        try:
            entry = library.entry_for_token(token)
        except library.DownloadError as error:
            return HttpResponse(error.message, status=error.status, content_type='text/plain; charset=utf-8')
        handle = entry.product.file.open('rb')
        response = FileResponse(handle, as_attachment=True, filename=library.filename_for(entry.product))
        response['Cache-Control'] = 'private, no-store'
        return response


class ClubProductsView(APIView):
    """GET shop/clubs/{club_id}/products/ — the club's kit, recommendations and matching products."""
    permission_classes = [permissions.AllowAny]

    def get(self, request, club_id):
        from educlubs.models import Club
        club = get_object_or_404(Club.objects.select_related('level', 'subject'), pk=club_id)
        found = links.club_products(club)
        context = {'request': request}
        return Response({
            'club': {'id': club.pk, 'name': club.name},
            'kits': ClubProductSerializer(found['kits'], many=True, context=context).data,
            'recommended': ClubProductSerializer(found['recommended'], many=True, context=context).data,
            'related': ProductSerializer(found['related'], many=True, context=context).data,
        })


class BooklistViewSet(viewsets.ReadOnlyModelViewSet):
    """
    GET shop/booklists/?school={id or slug} — a school's active lists.
    GET shop/booklists/{id}/ — the items, with sizes to choose and stock.
    POST shop/booklists/{id}/add-to-cart/ — {items: [{item, quantity?, variant?}]} or nothing for "add all".
    """
    permission_classes = [permissions.AllowAny]
    pagination_class = None

    def get_queryset(self):
        qs = Booklist.objects.filter(is_active=True).select_related('school', 'level').prefetch_related(
            'items__product__category', 'items__product__variants', 'items__product__levels',
            'items__product__subjects', 'items__variant')
        school = self.request.query_params.get('school')
        if self.action == 'list' and school:
            found = find_school(school)
            qs = qs.filter(school=found) if found else qs.none()
        return qs

    def get_serializer_class(self):
        return BooklistDetailSerializer if self.action != 'list' else BooklistSerializer

    @action(detail=True, methods=['post'], url_path='add-to-cart',
            permission_classes=[permissions.IsAuthenticated])
    def add_to_cart(self, request, pk=None):
        booklist = self.get_object()
        selections = request.data.get('items')
        if selections is not None and not isinstance(selections, list):
            return Response({'error': 'items must be a list.', 'code': 'invalid'}, status=400)
        added, skipped = links.add_booklist_to_cart(request.user, booklist, selections)
        cart = cart_rules.get_cart(request.user)
        return Response({'added': added, 'skipped': skipped,
                         'cart': CartSerializer(cart, context={'request': request}).data})
