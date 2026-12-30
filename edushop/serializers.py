from rest_framework import serializers
from . import cart as cart_rules
from . import links
from .library import filename_for
from .models import (
    Address, Booklist, BooklistItem, Bundle, CartItem, Category, ClubProduct, Level, LibraryItem, Order, OrderItem,
    OrderStatusEvent, Product, ProductImage, ProductReview, ProductVariant, Refund, ShopSettings, Subject, Wishlist,
)
from payments.serializers import TransactionSerializer

class CategorySerializer(serializers.ModelSerializer):
    product_count = serializers.IntegerField(read_only=True, default=None)
    children = serializers.SerializerMethodField()

    class Meta:
        model = Category
        fields = ['id', 'name', 'slug', 'parent', 'image', 'description', 'is_active', 'position',
                  'product_count', 'children']

    def get_children(self, obj):
        kids = self.context.get('children_map', {}).get(obj.pk, [])
        if self.context.get('nested'):
            return CategorySerializer(kids, many=True, context=self.context).data
        return [c.pk for c in kids]


class LevelSerializer(serializers.ModelSerializer):
    class Meta:
        model = Level
        fields = ['id', 'code', 'name', 'stage']


class SubjectSerializer(serializers.ModelSerializer):
    class Meta:
        model = Subject
        fields = ['id', 'name', 'slug']


class ProductVariantSerializer(serializers.ModelSerializer):
    price = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    in_stock = serializers.BooleanField(read_only=True)
    available_stock = serializers.SerializerMethodField()

    class Meta:
        model = ProductVariant
        fields = ['id', 'name', 'sku', 'price', 'in_stock', 'available_stock']

    def get_available_stock(self, obj):
        return obj.stock if obj.product.track_stock else None


class ProductImageSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductImage
        fields = ['id', 'image', 'alt']


class ProductSerializer(serializers.ModelSerializer):
    """Product card data. Never includes the downloadable file."""
    category_name = serializers.CharField(source='category.name', read_only=True)
    category_slug = serializers.CharField(source='category.slug', read_only=True)
    is_digital = serializers.BooleanField(read_only=True)
    on_sale = serializers.BooleanField(read_only=True)
    discount_percent = serializers.IntegerField(read_only=True)
    in_stock = serializers.BooleanField(read_only=True)
    available_stock = serializers.IntegerField(read_only=True, allow_null=True)
    has_variants = serializers.BooleanField(read_only=True)
    price_from = serializers.SerializerMethodField()
    levels = LevelSerializer(many=True, read_only=True)
    subjects = SubjectSerializer(many=True, read_only=True)

    class Meta:
        model = Product
        fields = [
            'id', 'slug', 'title', 'short_description', 'category', 'category_name', 'category_slug', 'kind',
            'is_digital', 'price', 'compare_at_price', 'on_sale', 'discount_percent', 'price_from', 'image',
            'in_stock', 'available_stock', 'has_variants', 'author', 'language', 'levels', 'subjects',
            'is_featured', 'sku', 'rating_avg', 'rating_count', 'created_at',
        ]

    def get_price_from(self, obj):
        """Lowest price across sizes when sizes are priced differently, else null."""
        prices = {v.price for v in obj.active_variants()}
        if len(prices) > 1:
            return f'{min(prices):.2f}'
        return None


class ProductReviewSerializer(serializers.ModelSerializer):
    author = serializers.SerializerMethodField()
    verified = serializers.SerializerMethodField()
    variant_name = serializers.SerializerMethodField()

    class Meta:
        model = ProductReview
        fields = ['id', 'rating', 'title', 'body', 'author', 'verified', 'variant_name', 'status', 'staff_reply',
                  'replied_at', 'created_at', 'updated_at']

    def get_author(self, obj):
        """First name and initial only."""
        user = obj.user
        first = (user.first_name or user.username or 'Customer').strip().split(' ')[0]
        last = (user.last_name or '').strip()
        return f'{first} {last[0]}.' if last else first

    def get_verified(self, obj):
        return obj.order_item_id is not None

    def get_variant_name(self, obj):
        return obj.order_item.variant_name if obj.order_item_id else ''


class ProductDetailSerializer(ProductSerializer):
    variants = serializers.SerializerMethodField()
    images = ProductImageSerializer(many=True, read_only=True)
    breadcrumb = serializers.SerializerMethodField()

    class Meta(ProductSerializer.Meta):
        fields = ProductSerializer.Meta.fields + ['description', 'variants', 'images', 'breadcrumb', 'clubs',
                                                  'reviews', 'stock_alerts', 'updated_at']

    clubs = serializers.SerializerMethodField()
    reviews = serializers.SerializerMethodField()
    stock_alerts = serializers.SerializerMethodField()

    def get_reviews(self, obj):
        """Rating summary and whether this customer can review; the reviews themselves are paged separately."""
        from .engagement import rating_summary, review_status
        user = getattr(self.context.get('request'), 'user', None)
        can, reason = review_status(user, obj)
        mine = obj.reviews.filter(user=user).first() if user and user.is_authenticated else None
        return {**rating_summary(obj), 'can_review': can, 'blocked_reason': reason,
                'mine': ProductReviewSerializer(mine, context=self.context).data if mine else None}

    def get_stock_alerts(self, obj):
        """Which sizes (null for the product itself) this customer asked to hear about."""
        from .engagement import my_alerts
        return my_alerts(getattr(self.context.get('request'), 'user', None), obj)

    def get_clubs(self, obj):
        """Clubs that list this product ("Used in clubs")."""
        return [
            {'id': link.club_id, 'name': link.club.name, 'icon': link.club.icon, 'role': link.role,
             'role_label': link.get_role_display(), 'note': link.note}
            for link in obj.club_links.select_related('club').order_by('role', 'position')
        ]

    def get_variants(self, obj):
        return ProductVariantSerializer(obj.active_variants(), many=True, context=self.context).data

    def get_breadcrumb(self, obj):
        return [{'id': c.pk, 'name': c.name, 'slug': c.slug} for c in obj.category.breadcrumb()]


class ProductWriteSerializer(serializers.ModelSerializer):
    """Staff-only create/update through the API."""

    class Meta:
        model = Product
        fields = [
            'id', 'slug', 'title', 'short_description', 'description', 'category', 'kind', 'price',
            'compare_at_price', 'track_stock', 'stock', 'image', 'sku', 'file', 'author', 'language',
            'levels', 'subjects', 'is_active', 'is_featured',
        ]
        extra_kwargs = {'slug': {'required': False}}

    def validate(self, attrs):
        price = attrs.get('price', getattr(self.instance, 'price', None))
        compare = attrs.get('compare_at_price', getattr(self.instance, 'compare_at_price', None))
        if compare is not None and price is not None and compare <= price:
            raise serializers.ValidationError({'compare_at_price': 'Must be higher than the price, or empty.'})
        return attrs


class CartItemSerializer(serializers.ModelSerializer):
    product_details = ProductSerializer(source='product', read_only=True)
    variant_name = serializers.CharField(source='variant.name', read_only=True, default='')
    unit_price = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    line_total = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    message = serializers.SerializerMethodField()
    available = serializers.SerializerMethodField()
    previous_price = serializers.SerializerMethodField()
    max_quantity = serializers.SerializerMethodField()

    class Meta:
        model = CartItem
        fields = ['id', 'product', 'product_details', 'variant', 'variant_name', 'unit_price', 'quantity',
                  'line_total', 'status', 'message', 'available', 'previous_price', 'max_quantity', 'added_at']

    def _state(self, obj):
        if not hasattr(obj, 'state'):
            obj.state = cart_rules.line_state(obj)
        return obj.state

    def get_line_total(self, obj):
        return f'{obj.unit_price * obj.quantity:.2f}'

    def get_status(self, obj):
        return self._state(obj)['status']

    def get_message(self, obj):
        return self._state(obj)['message']

    def get_available(self, obj):
        return self._state(obj)['available']

    def get_previous_price(self, obj):
        previous = self._state(obj)['previous_price']
        return None if previous is None else f'{previous:.2f}'

    def get_max_quantity(self, obj):
        return cart_rules.max_quantity(obj, self._state(obj)['available'])


class CartSerializer(serializers.BaseSerializer):
    """The cart with live totals, per-line status and warnings."""

    def to_representation(self, cart):
        summary = cart_rules.summarize(cart)
        money = lambda value: f'{value:.2f}'  # noqa: E731
        return {
            'id': cart.pk,
            'items': CartItemSerializer(summary['lines'], many=True, context=self.context).data,
            'item_count': summary['item_count'],
            'total_items': summary['item_count'],
            'line_count': summary['line_count'],
            'subtotal': money(summary['subtotal']),
            'savings': money(summary['savings']),
            'discount_total': money(summary['discount_total']),
            'total': money(summary['total']),
            'currency': 'UGX',
            'coupon': summary['coupon'],
            'warnings': summary['warnings'],
            'can_checkout': summary['can_checkout'],
            'updated_at': cart.updated_at,
        }

class OrderItemSerializer(serializers.ModelSerializer):
    product_details = ProductSerializer(source='product', read_only=True)
    title = serializers.CharField(source='display_title', read_only=True)
    line_total = serializers.SerializerMethodField()

    class Meta:
        model = OrderItem
        fields = ['id', 'product', 'product_details', 'variant', 'variant_name', 'title', 'sku', 'kind', 'quantity',
                  'price', 'discount', 'line_total', 'fulfilment_status', 'refunded_quantity', 'library_item']

    library_item = serializers.SerializerMethodField()

    def get_line_total(self, obj):
        return f'{obj.line_total:.2f}'

    def get_library_item(self, obj):
        """The customer's library entry for a paid download, so the order page can offer it."""
        owned = self.context.get('library')
        return owned.get(obj.product_id) if owned and obj.kind == Product.KIND_DIGITAL else None


class OrderEventSerializer(serializers.ModelSerializer):
    label = serializers.SerializerMethodField()

    class Meta:
        model = OrderStatusEvent
        fields = ['id', 'from_status', 'to_status', 'label', 'actor_type', 'note', 'created_at']

    def get_label(self, obj):
        if obj.from_status == obj.to_status:
            return 'Refund' if obj.note.startswith('Refund ') else 'Update'
        if not obj.from_status and obj.to_status == Order.PENDING_PAYMENT:
            return 'Order placed'
        return dict(Order.STATUS_CHOICES).get(obj.to_status, obj.to_status)


class OrderSerializer(serializers.ModelSerializer):
    items = OrderItemSerializer(many=True, read_only=True)
    transaction_details = TransactionSerializer(source='transaction', read_only=True)
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    delivery_method_label = serializers.CharField(source='get_delivery_method_display', read_only=True)
    total = serializers.DecimalField(source='total_price', max_digits=12, decimal_places=2, read_only=True)
    amount_due = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)
    item_count = serializers.SerializerMethodField()
    can_pay = serializers.SerializerMethodField()
    can_cancel = serializers.SerializerMethodField()
    receipt_transaction = serializers.SerializerMethodField()
    refund_status = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = ['id', 'code', 'status', 'status_label', 'subtotal', 'delivery_fee', 'discount_total', 'coupon_code',
                  'total',
                  'total_price', 'wallet_applied', 'amount_due', 'refunded_total', 'refund_status', 'item_count', 'items', 'delivery_method',
                  'delivery_method_label', 'delivery_place', 'hold_expires_at', 'can_pay', 'can_cancel',
                  'transaction', 'transaction_details', 'receipt_transaction', 'created_at', 'paid_at']

    def get_refund_status(self, obj):
        """'requested' while a refund is in progress, 'partial' after a part refund, else ''."""
        refunds = list(obj.refunds.all())
        if any(r.status in Refund.OPEN_STATES for r in refunds):
            return 'requested'
        if obj.refunded_total and obj.status != Order.REFUNDED:
            return 'partial'
        return ''

    def get_item_count(self, obj):
        return sum(item.quantity for item in obj.items.all())

    def get_can_pay(self, obj):
        return obj.status == Order.PENDING_PAYMENT

    def get_can_cancel(self, obj):
        return obj.status == Order.PENDING_PAYMENT

    def get_receipt_transaction(self, obj):
        """The completed payment whose receipt covers this order, if any."""
        if (obj.is_paid or obj.status == Order.REFUNDED) and obj.transaction and obj.transaction.status == 'COMPLETED':
            return str(obj.transaction.pk)
        return None


class RefundSerializer(serializers.ModelSerializer):
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    method_label = serializers.CharField(source='get_method_display', read_only=True)
    reason_label = serializers.CharField(source='get_reason_display', read_only=True)
    items = serializers.SerializerMethodField()

    class Meta:
        model = Refund
        fields = ['code', 'status', 'status_label', 'amount', 'method', 'method_label', 'reason', 'reason_label',
                  'details', 'include_delivery', 'payout_reference', 'customer_message', 'decline_reason', 'items',
                  'created_at', 'decided_at', 'completed_at']

    def get_items(self, obj):
        return [{'item': line.order_item_id, 'title': line.order_item.display_title, 'quantity': line.quantity,
                 'amount': f'{line.amount:.2f}'} for line in obj.items.all()]


class OrderDetailSerializer(OrderSerializer):
    events = OrderEventSerializer(many=True, read_only=True)
    payments = serializers.SerializerMethodField()
    refunds = RefundSerializer(many=True, read_only=True)
    refund = serializers.SerializerMethodField()

    class Meta(OrderSerializer.Meta):
        fields = OrderSerializer.Meta.fields + [
            'contact_name', 'contact_phone', 'contact_email', 'recipient_name', 'recipient_phone', 'address_line',
            'landmark', 'learner_name', 'learner_class', 'delivery_eta', 'notes', 'cancel_reason', 'delivered_at',
            'completed_at', 'cancelled_at', 'events', 'payments', 'refunds', 'refund',
        ]

    def get_refund(self, obj):
        """What the order page needs to offer a refund request."""
        from . import refunds as refund_rules
        can, why = refund_rules.customer_refund_status(obj)
        shop = ShopSettings.load()
        whole_before_delivery = obj.status in refund_rules.NOT_YET_DELIVERED
        return {
            'can_request': can,
            'blocked_reason': why,
            'items': refund_rules.customer_refundable_items(obj) if can else {},
            'delivery_fee_back': whole_before_delivery and not refund_rules.delivery_fee_refunded(obj),
            'reasons': [{'value': v, 'label': l} for v, l in Refund.REASON_CHOICES],
            'policy': shop.refund_policy,
            'policy_url': shop.refund_policy_url,
            'window_days': shop.refund_window_days,
        }

    def get_payments(self, obj):
        return [
            {'merchant_reference': t.merchant_reference, 'amount': f'{t.amount:.2f}', 'status': t.status,
             'method': t.payment_method or '', 'created_at': t.created_at}
            for t in obj.payment_attempts.order_by('-created_at')
        ]


class AddressSerializer(serializers.ModelSerializer):
    zone_name = serializers.CharField(source='zone.name', read_only=True, default='')
    zone_active = serializers.BooleanField(source='zone.is_active', read_only=True, default=False)

    class Meta:
        model = Address
        fields = ['id', 'label', 'recipient_name', 'phone', 'zone', 'zone_name', 'zone_active', 'address_line',
                  'landmark', 'is_default', 'created_at']
        read_only_fields = ['created_at']

    def validate_zone(self, zone):
        if zone is None or not zone.is_active:
            raise serializers.ValidationError('Choose a delivery area.')
        return zone

    def validate_phone(self, phone):
        from .checkout import PHONE_RE
        if not PHONE_RE.match(phone.strip()):
            raise serializers.ValidationError('Enter a valid phone number.')
        return phone.strip()


class BundleSerializer(serializers.ModelSerializer):
    products = ProductSerializer(many=True, read_only=True)

    class Meta:
        model = Bundle
        fields = ['id', 'title', 'description', 'products', 'price', 'image', 'is_active']

class WishlistSerializer(serializers.ModelSerializer):
    """Only products customers can still see are listed."""
    products = serializers.SerializerMethodField()
    products_details = serializers.SerializerMethodField()

    class Meta:
        model = Wishlist
        fields = ['id', 'products', 'products_details', 'updated_at']

    def _visible(self, obj):
        if not hasattr(obj, '_visible_products'):
            obj._visible_products = list(
                Product.objects.visible().filter(wishlisted_by=obj).prefetch_related('variants').order_by('title'))
        return obj._visible_products

    def get_products(self, obj):
        return [p.pk for p in self._visible(obj)]

    def get_products_details(self, obj):
        return ProductSerializer(self._visible(obj), many=True, context=self.context).data


class LibraryItemSerializer(serializers.ModelSerializer):
    product = serializers.SerializerMethodField()
    filename = serializers.SerializerMethodField()
    file_ready = serializers.SerializerMethodField()
    order_code = serializers.CharField(source='order_item.order.code', read_only=True, default=None)

    class Meta:
        model = LibraryItem
        fields = ['id', 'product', 'filename', 'file_ready', 'order_code', 'granted_at', 'download_count',
                  'last_downloaded_at', 'is_active', 'revoke_reason']

    def get_product(self, obj):
        p = obj.product
        image = p.image.url if p.image else None
        request = self.context.get('request')
        if image and request and image.startswith('/'):
            image = request.build_absolute_uri(image)
        return {'id': p.pk, 'slug': p.slug, 'title': p.title, 'author': p.author, 'image': image,
                'category_name': p.category.name}

    def get_filename(self, obj):
        return filename_for(obj.product)

    def get_file_ready(self, obj):
        return bool(obj.product.file)


class ClubProductSerializer(serializers.ModelSerializer):
    product = ProductSerializer(read_only=True)
    role_label = serializers.CharField(source='get_role_display', read_only=True)

    class Meta:
        model = ClubProduct
        fields = ['id', 'role', 'role_label', 'note', 'product']


class BooklistSerializer(serializers.ModelSerializer):
    school = serializers.SerializerMethodField()
    level = LevelSerializer(read_only=True)
    term_label = serializers.CharField(source='get_term_display', read_only=True)
    item_count = serializers.SerializerMethodField()
    estimated_total = serializers.SerializerMethodField()

    class Meta:
        model = Booklist
        fields = ['id', 'title', 'school', 'level', 'year', 'term', 'term_label', 'notes', 'item_count',
                  'estimated_total', 'updated_at']

    def get_school(self, obj):
        return {'id': obj.school_id, 'name': obj.school.name, 'slug': obj.school.slug}

    def _items(self, obj):
        return [item for item in obj.items.all()]

    def get_item_count(self, obj):
        return len(self._items(obj))

    def get_estimated_total(self, obj):
        total = sum((item.product.price_for(item.variant) * item.quantity for item in self._items(obj)
                     if item.product.is_active), 0)
        return f'{total:.2f}'


class BooklistItemSerializer(serializers.ModelSerializer):
    product = ProductSerializer(read_only=True)
    variant = ProductVariantSerializer(read_only=True)
    options = serializers.SerializerMethodField()
    unit_price = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    message = serializers.SerializerMethodField()

    class Meta:
        model = BooklistItem
        fields = ['id', 'product', 'variant', 'options', 'quantity', 'is_required', 'note', 'unit_price', 'status',
                  'message']

    def _state(self, obj):
        if not hasattr(obj, '_state_cache'):
            obj._state_cache = links.item_state(obj)
        return obj._state_cache

    def get_options(self, obj):
        """Sizes to choose from when the school didn't fix one."""
        if obj.variant_id or not obj.product.has_variants:
            return []
        return ProductVariantSerializer(obj.product.active_variants(), many=True, context=self.context).data

    def get_unit_price(self, obj):
        return f'{obj.product.price_for(obj.variant):.2f}'

    def get_status(self, obj):
        return self._state(obj)['status']

    def get_message(self, obj):
        return self._state(obj)['message']


class BooklistDetailSerializer(BooklistSerializer):
    items = BooklistItemSerializer(many=True, read_only=True)

    class Meta(BooklistSerializer.Meta):
        fields = BooklistSerializer.Meta.fields + ['items']
