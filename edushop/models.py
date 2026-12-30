from decimal import Decimal

from django.db import models
from django.conf import settings
from django.utils.text import slugify
from payments.models import Transaction

from .storage import get_private_storage, product_file_path

class Category(models.Model):
    name = models.CharField(max_length=255)
    slug = models.SlugField(unique=True)
    parent = models.ForeignKey('self', null=True, blank=True, related_name='children', on_delete=models.CASCADE)
    image = models.ImageField(upload_to='categories/', blank=True, null=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    position = models.PositiveIntegerField(default=0, help_text='Lower numbers are listed first.')

    class Meta:
        verbose_name_plural = 'Categories'
        ordering = ['position', 'name']

    def __str__(self):
        return f'{self.parent} › {self.name}' if self.parent_id else self.name

    def descendant_ids(self):
        """This category's id plus the ids of every category below it."""
        ids, frontier = [self.pk], [self.pk]
        while frontier:
            frontier = list(Category.objects.filter(parent_id__in=frontier).values_list('pk', flat=True))
            frontier = [pk for pk in frontier if pk not in ids]
            ids.extend(frontier)
        return ids

    def breadcrumb(self):
        trail, node, seen = [], self, set()
        while node is not None and node.pk not in seen:
            seen.add(node.pk)
            trail.insert(0, node)
            node = node.parent
        return trail


class Level(models.Model):
    """Class level a product is meant for (P1–P7, S1–S6, ...)."""
    STAGE_CHOICES = (
        ('PRE', 'Pre-primary'), ('PRIMARY', 'Primary'), ('SECONDARY', 'Secondary'),
        ('TERTIARY', 'Tertiary'), ('OTHER', 'Other'),
    )
    code = models.CharField(max_length=20, unique=True, help_text='Short code, e.g. P4 or S3.')
    name = models.CharField(max_length=100)
    stage = models.CharField(max_length=20, choices=STAGE_CHOICES, default='OTHER')
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['position', 'code']

    def __str__(self):
        return self.name


class Subject(models.Model):
    name = models.CharField(max_length=100, unique=True)
    slug = models.SlugField(max_length=120, unique=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['position', 'name']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = unique_slug(Subject, self.name, self.pk)
        super().save(*args, **kwargs)


def unique_slug(model, text, pk=None, max_length=50):
    base = (slugify(text) or 'item')[:max_length - 6].strip('-') or 'item'
    slug, n = base, 2
    while model.objects.filter(slug=slug).exclude(pk=pk).exists():
        slug = f'{base}-{n}'
        n += 1
    return slug


class ProductQuerySet(models.QuerySet):
    def visible(self):
        """What customers may see: active products in active categories."""
        return self.filter(is_active=True, category__is_active=True)


class Product(models.Model):
    KIND_PHYSICAL = 'PHYSICAL'
    KIND_DIGITAL = 'DIGITAL'
    KIND_CHOICES = (
        (KIND_PHYSICAL, 'Physical item (delivered)'),
        (KIND_DIGITAL, 'Digital download'),
    )

    category = models.ForeignKey(Category, related_name='products', on_delete=models.PROTECT)
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, default=KIND_PHYSICAL)
    title = models.CharField(max_length=255)
    slug = models.SlugField(max_length=280, unique=True, blank=True)
    description = models.TextField(blank=True)
    short_description = models.TextField(blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2, help_text='What the customer pays.')
    compare_at_price = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text='Optional old price, shown crossed out when higher than the price.',
    )
    track_stock = models.BooleanField(default=True, help_text='Untick for items that never run out.')
    stock = models.PositiveIntegerField(default=0, help_text='Used when the product has no variants.')
    image = models.ImageField(upload_to='products/', blank=True, null=True)
    sku = models.CharField(max_length=100, unique=True, null=True, blank=True)
    file = models.FileField(upload_to=product_file_path, storage=get_private_storage, blank=True, null=True,
                            max_length=255,
                            help_text='The download for digital products. Kept private; buyers get '
                                      'short-lived links from their library.')
    author = models.CharField(max_length=255, blank=True)
    language = models.CharField(max_length=50, default='English')
    levels = models.ManyToManyField(Level, related_name='products', blank=True)
    subjects = models.ManyToManyField(Subject, related_name='products', blank=True)
    is_active = models.BooleanField(default=True)
    is_featured = models.BooleanField(default=False)
    # Kept up to date from approved reviews.
    rating_avg = models.DecimalField(max_digits=3, decimal_places=2, default=0)
    rating_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ProductQuerySet.as_manager()

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['is_active', 'category']),
            models.Index(fields=['kind']),
            models.Index(fields=['price']),
        ]

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = unique_slug(Product, self.title, self.pk, max_length=280)
        if self.sku == '':
            self.sku = None
        if self.kind == self.KIND_DIGITAL:
            self.track_stock = False
        super().save(*args, **kwargs)

    @property
    def is_digital(self):
        return self.kind == self.KIND_DIGITAL

    def active_variants(self):
        cached = getattr(self, '_prefetched_objects_cache', {}).get('variants')
        if cached is not None:
            return [v for v in cached if v.is_active]
        return list(self.variants.filter(is_active=True))

    @property
    def has_variants(self):
        return bool(self.active_variants())

    def price_for(self, variant=None):
        if variant is not None and variant.price_override is not None:
            return variant.price_override
        return self.price

    @property
    def on_sale(self):
        return bool(self.compare_at_price and self.compare_at_price > self.price)

    @property
    def discount_percent(self):
        if not self.on_sale:
            return 0
        return int(round((1 - self.price / self.compare_at_price) * 100))

    @property
    def available_stock(self):
        """Units that can be sold, or None when stock isn't tracked."""
        if not self.track_stock:
            return None
        variants = self.active_variants()
        if variants:
            return sum(v.stock for v in variants)
        return self.stock

    @property
    def in_stock(self):
        available = self.available_stock
        return available is None or available > 0

    def stock_for(self, variant=None):
        if not self.track_stock:
            return None
        return variant.stock if variant is not None else self.stock


class ProductVariant(models.Model):
    """A sellable option of a product, such as a uniform size."""
    product = models.ForeignKey(Product, related_name='variants', on_delete=models.CASCADE)
    name = models.CharField(max_length=100, help_text='e.g. "Size 10" or "Age 6-7 / Blue".')
    sku = models.CharField(max_length=100, unique=True, null=True, blank=True)
    price_override = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True,
                                         help_text='Leave empty to use the product price.')
    stock = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['position', 'id']
        constraints = [models.UniqueConstraint(fields=['product', 'name'], name='uniq_variant_name_per_product')]

    def __str__(self):
        return f'{self.product.title} – {self.name}'

    def save(self, *args, **kwargs):
        if self.sku == '':
            self.sku = None
        super().save(*args, **kwargs)

    @property
    def price(self):
        return self.product.price_for(self)

    @property
    def in_stock(self):
        return not self.product.track_stock or self.stock > 0


class ProductImage(models.Model):
    product = models.ForeignKey(Product, related_name='images', on_delete=models.CASCADE)
    image = models.ImageField(upload_to='products/gallery/')
    alt = models.CharField(max_length=255, blank=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['position', 'id']

    def __str__(self):
        return self.alt or f'Image of {self.product.title}'


class Cart(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='cart')
    coupon_code = models.CharField(max_length=40, blank=True)
    reminded_at = models.DateTimeField(null=True, blank=True, help_text='When the last "still in your cart" '
                                                                        'reminder was sent.')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Cart for {self.user.username}"

class CartItem(models.Model):
    MAX_QUANTITY = 99

    cart = models.ForeignKey(Cart, related_name='items', on_delete=models.CASCADE)
    product = models.ForeignKey(Product, on_delete=models.CASCADE)
    variant = models.ForeignKey(ProductVariant, null=True, blank=True, on_delete=models.CASCADE)
    quantity = models.PositiveIntegerField(default=1)
    # Price the customer saw when adding (or last confirmed); used to flag price changes.
    price_seen = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    added_at = models.DateTimeField(auto_now_add=True, null=True)
    updated_at = models.DateTimeField(auto_now=True, null=True)

    class Meta:
        ordering = ['added_at', 'id']
        constraints = [
            models.UniqueConstraint(fields=['cart', 'product'], condition=models.Q(variant__isnull=True),
                                    name='uniq_cart_product_no_variant'),
            models.UniqueConstraint(fields=['cart', 'product', 'variant'], condition=models.Q(variant__isnull=False),
                                    name='uniq_cart_product_variant'),
        ]

    def __str__(self):
        label = f"{self.product.title} ({self.variant.name})" if self.variant_id else self.product.title
        return f"{self.quantity} x {label}"

    @property
    def unit_price(self):
        return self.product.price_for(self.variant)

class DeliveryZone(models.Model):
    """An area the shop delivers to, with its fee. Managed by staff."""
    name = models.CharField(max_length=100, unique=True)
    description = models.CharField(max_length=255, blank=True, help_text='Areas covered, shown to customers.')
    fee = models.DecimalField(max_digits=10, decimal_places=2)
    free_over = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True,
                                    help_text='Delivery is free when the order subtotal reaches this amount.')
    eta = models.CharField('Delivery time', max_length=100, blank=True, help_text='e.g. "1–2 working days"')
    is_active = models.BooleanField(default=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['position', 'name']

    def __str__(self):
        return self.name

    def fee_for(self, subtotal):
        if self.free_over is not None and subtotal >= self.free_over:
            return Decimal('0')
        return self.fee


class PickupPoint(models.Model):
    """A place customers collect orders from."""
    name = models.CharField(max_length=100)
    address = models.CharField(max_length=255)
    opening_hours = models.CharField(max_length=150, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    is_active = models.BooleanField(default=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['position', 'name']

    def __str__(self):
        return self.name


class ShopSettings(models.Model):
    """Shop-wide options (a single row, edited in the admin)."""
    school_delivery_enabled = models.BooleanField(
        'Deliver to schools', default=False, help_text='Let customers have orders delivered to a learner\'s school.')
    school_delivery_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    school_delivery_free_over = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    school_delivery_eta = models.CharField(max_length=100, blank=True, help_text='e.g. "Within 5 school days"')
    order_hold_minutes = models.PositiveIntegerField(
        default=120, help_text='How long an unpaid order keeps its items reserved before it is cancelled.')
    refund_window_days = models.PositiveIntegerField(
        default=7, help_text='Days after delivery during which customers can ask for a refund from their account. '
                             'Staff can refund at any time.')
    refund_policy = models.TextField(
        blank=True, help_text='Short summary shown to customers when they ask for a refund.')
    refund_policy_url = models.URLField(blank=True, help_text='Link to the full refund and returns policy.')

    class Meta:
        verbose_name = verbose_name_plural = 'Shop settings'

    def __str__(self):
        return 'Shop settings'

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def school_fee_for(self, subtotal):
        if self.school_delivery_free_over is not None and subtotal >= self.school_delivery_free_over:
            return Decimal('0')
        return self.school_delivery_fee


class Address(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='addresses')
    label = models.CharField(max_length=50, blank=True, help_text='e.g. Home, Office')
    recipient_name = models.CharField(max_length=150)
    phone = models.CharField(max_length=30)
    zone = models.ForeignKey(DeliveryZone, on_delete=models.SET_NULL, null=True, related_name='addresses')
    address_line = models.CharField('Street / area', max_length=255)
    landmark = models.CharField(max_length=255, blank=True)
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-is_default', '-created_at']
        verbose_name_plural = 'Addresses'

    def __str__(self):
        return f'{self.label or self.recipient_name}: {self.address_line}'


def _short_code(prefix):
    import secrets
    from django.utils import timezone
    alphabet = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ'
    return f"{prefix}-{timezone.now():%y%m}-{''.join(secrets.choice(alphabet) for _ in range(5))}"


def new_order_code():
    return _short_code('ES')


def new_refund_code():
    return _short_code('RF')


class Order(models.Model):
    PENDING_PAYMENT = 'PENDING_PAYMENT'
    PAID = 'PAID'
    PROCESSING = 'PROCESSING'
    READY_FOR_PICKUP = 'READY_FOR_PICKUP'
    OUT_FOR_DELIVERY = 'OUT_FOR_DELIVERY'
    DELIVERED = 'DELIVERED'
    COMPLETED = 'COMPLETED'
    CANCELLED = 'CANCELLED'
    REFUNDED = 'REFUNDED'
    STATUS_CHOICES = (
        (PENDING_PAYMENT, 'Awaiting payment'),
        (PAID, 'Paid'),
        (PROCESSING, 'Being prepared'),
        (READY_FOR_PICKUP, 'Ready for pickup'),
        (OUT_FOR_DELIVERY, 'Out for delivery'),
        (DELIVERED, 'Delivered'),
        (COMPLETED, 'Completed'),
        (CANCELLED, 'Cancelled'),
        (REFUNDED, 'Refunded'),
    )
    # Orders in these states have been paid for.
    PAID_STATES = (PAID, PROCESSING, READY_FOR_PICKUP, OUT_FOR_DELIVERY, DELIVERED, COMPLETED)

    DELIVERY = 'DELIVERY'
    PICKUP = 'PICKUP'
    SCHOOL = 'SCHOOL'
    NO_DELIVERY = 'NONE'
    DELIVERY_METHODS = (
        (DELIVERY, 'Home or office delivery'),
        (PICKUP, 'Pickup'),
        (SCHOOL, 'Delivery to school'),
        (NO_DELIVERY, 'No delivery (downloads only)'),
    )

    code = models.CharField(max_length=20, unique=True, default=new_order_code, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='orders')
    # The latest payment attempt.
    transaction = models.ForeignKey(Transaction, on_delete=models.SET_NULL, null=True, blank=True, related_name='orders')
    # Every payment attempt, so a late success on an older attempt still finds its order.
    payment_attempts = models.ManyToManyField(Transaction, blank=True, related_name='shop_orders')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=PENDING_PAYMENT, db_index=True)

    # Money. total_price is the grand total: subtotal + delivery_fee - discount_total.
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    delivery_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    discount_total = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    total_price = models.DecimalField(max_digits=12, decimal_places=2)
    wallet_applied = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    coupon = models.ForeignKey('Coupon', on_delete=models.SET_NULL, null=True, blank=True, related_name='orders')
    coupon_code = models.CharField(max_length=40, blank=True)
    refunded_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    # Contact and delivery, copied at checkout so later edits don't change the order.
    contact_name = models.CharField(max_length=150, blank=True)
    contact_phone = models.CharField(max_length=30, blank=True)
    contact_email = models.EmailField(blank=True)
    delivery_method = models.CharField(max_length=10, choices=DELIVERY_METHODS, default=DELIVERY)
    delivery_zone = models.ForeignKey(DeliveryZone, on_delete=models.SET_NULL, null=True, blank=True,
                                      related_name='orders')
    pickup_point = models.ForeignKey(PickupPoint, on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='orders')
    school = models.ForeignKey('edupedia.School', on_delete=models.SET_NULL, null=True, blank=True,
                               related_name='shop_orders')
    delivery_place = models.CharField(max_length=150, blank=True, help_text='Zone, pickup point or school name.')
    recipient_name = models.CharField(max_length=150, blank=True)
    recipient_phone = models.CharField(max_length=30, blank=True)
    address_line = models.CharField(max_length=255, blank=True)
    landmark = models.CharField(max_length=255, blank=True)
    learner_name = models.CharField(max_length=150, blank=True)
    learner_class = models.CharField(max_length=50, blank=True)
    delivery_eta = models.CharField(max_length=100, blank=True)
    notes = models.TextField(blank=True)

    stock_held = models.BooleanField(default=False, help_text='Items are reserved for this order.')
    hold_expires_at = models.DateTimeField(null=True, blank=True)
    needs_attention = models.BooleanField(default=False, help_text='Something needs a person to look at it.')
    staff_note = models.TextField(blank=True)
    cancel_reason = models.CharField(max_length=255, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['status', 'hold_expires_at'], name='order_status_hold_idx')]

    def __str__(self):
        return self.code

    @property
    def amount_due(self):
        """What is left to pay after the wallet part."""
        return max(self.total_price - self.wallet_applied, Decimal('0'))

    @property
    def is_paid(self):
        return self.status in self.PAID_STATES

    @property
    def refundable_total(self):
        return max(self.total_price - self.refunded_total, Decimal('0'))

    @property
    def has_physical_items(self):
        return any(item.kind != Product.KIND_DIGITAL for item in self.items.all())


class OrderItem(models.Model):
    FULFILMENT_CHOICES = (
        ('PENDING', 'Pending'),
        ('FULFILLED', 'Fulfilled'),
        ('CANCELLED', 'Cancelled'),
        ('REFUNDED', 'Refunded'),
    )
    order = models.ForeignKey(Order, related_name='items', on_delete=models.CASCADE)
    # PROTECT: a product that has been sold cannot be deleted (deactivate it instead).
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    variant = models.ForeignKey(ProductVariant, null=True, blank=True, on_delete=models.SET_NULL)
    # Copied at checkout so the order reads the same after catalogue edits.
    title = models.CharField(max_length=255, blank=True)
    sku = models.CharField(max_length=100, blank=True)
    kind = models.CharField(max_length=20, choices=Product.KIND_CHOICES, default=Product.KIND_PHYSICAL)
    variant_name = models.CharField(max_length=100, blank=True)
    quantity = models.PositiveIntegerField(default=1)
    price = models.DecimalField('Unit price', max_digits=10, decimal_places=2)
    discount = models.DecimalField(max_digits=10, decimal_places=2, default=0,
                                   help_text='Coupon discount on this line (all units).')
    fulfilment_status = models.CharField(max_length=10, choices=FULFILMENT_CHOICES, default='PENDING')
    refunded_quantity = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"{self.quantity} x {self.display_title}"

    @property
    def display_title(self):
        title = self.title or self.product.title
        return f'{title} ({self.variant_name})' if self.variant_name else title

    @property
    def line_total(self):
        return self.price * self.quantity

    def paid_for(self, quantity):
        """What the customer actually paid for this many units, after the coupon."""
        share = (self.discount * quantity / self.quantity) if self.quantity else Decimal('0')
        return (self.price * quantity - share).quantize(Decimal('1'))


class OrderStatusEvent(models.Model):
    """The order's timeline: every status change, who made it and why."""
    ACTOR_CHOICES = (('customer', 'Customer'), ('staff', 'Staff'), ('system', 'System'))
    order = models.ForeignKey(Order, related_name='events', on_delete=models.CASCADE)
    from_status = models.CharField(max_length=20, blank=True)
    to_status = models.CharField(max_length=20)
    actor_type = models.CharField(max_length=10, choices=ACTOR_CHOICES, default='system')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                              related_name='+')
    note = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']

    def __str__(self):
        return f'{self.order.code}: {self.from_status or "—"} → {self.to_status}'


class Coupon(models.Model):
    """A discount code customers type at checkout."""
    PERCENT = 'PERCENT'
    FIXED = 'FIXED'
    FREE_DELIVERY = 'FREE_DELIVERY'
    KIND_CHOICES = (
        (PERCENT, 'Percentage off'),
        (FIXED, 'Fixed amount off'),
        (FREE_DELIVERY, 'Free delivery'),
    )

    code = models.CharField(max_length=40, unique=True, help_text='What customers type. Not case-sensitive.')
    description = models.CharField(max_length=200, blank=True,
                                   help_text='Shown to customers, e.g. "10% off stationery".')
    kind = models.CharField(max_length=15, choices=KIND_CHOICES, default=PERCENT)
    value = models.DecimalField(max_digits=10, decimal_places=2, default=0,
                                help_text='Percent (e.g. 10) or amount in UGX. Ignored for free delivery.')
    max_discount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True,
                                       help_text='Optional cap for percentage codes, in UGX.')
    min_subtotal = models.DecimalField('Minimum spend', max_digits=10, decimal_places=2, default=0)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    usage_limit = models.PositiveIntegerField(null=True, blank=True, help_text='Total uses. Empty for no limit.')
    per_customer_limit = models.PositiveIntegerField(null=True, blank=True, default=1,
                                                     help_text='Uses per customer. Empty for no limit.')
    first_order_only = models.BooleanField(default=False, help_text="Only for customers' first paid order.")
    categories = models.ManyToManyField(Category, blank=True, related_name='coupons',
                                        help_text='Only these categories (and the ones below them). Empty for all.')
    clubs = models.ManyToManyField('educlubs.Club', blank=True, related_name='coupons',
                                   help_text="Only products linked to these clubs. Empty for all.")
    schools = models.ManyToManyField('edupedia.School', blank=True, related_name='coupons',
                                     help_text='Only for orders delivered to these schools. Empty for all.')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.code

    def save(self, *args, **kwargs):
        self.code = (self.code or '').strip().upper()
        super().save(*args, **kwargs)


class ProductReview(models.Model):
    PENDING = 'PENDING'
    APPROVED = 'APPROVED'
    REJECTED = 'REJECTED'
    STATUS_CHOICES = ((PENDING, 'Waiting for approval'), (APPROVED, 'Published'), (REJECTED, 'Not published'))

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='reviews')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='product_reviews')
    order_item = models.ForeignKey('OrderItem', on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
                                   help_text='The purchase this review is based on.')
    rating = models.PositiveSmallIntegerField()
    title = models.CharField(max_length=120, blank=True)
    body = models.TextField(max_length=2000, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=PENDING, db_index=True)
    staff_reply = models.TextField(blank=True, help_text='Published under the review.')
    replied_at = models.DateTimeField(null=True, blank=True)
    moderation_note = models.CharField(max_length=255, blank=True, help_text='Internal only.')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(fields=['product', 'user'], name='review_one_per_product'),
            models.CheckConstraint(condition=models.Q(rating__gte=1, rating__lte=5), name='review_rating_1_to_5'),
        ]

    def __str__(self):
        return f'{self.rating}★ {self.product} by {self.user}'


class StockAlert(models.Model):
    """A customer asked to be emailed when a sold-out product (or size) is back."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='stock_alerts')
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='stock_alerts')
    variant = models.ForeignKey(ProductVariant, on_delete=models.CASCADE, null=True, blank=True,
                                related_name='stock_alerts')
    created_at = models.DateTimeField(auto_now_add=True)
    notified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [models.UniqueConstraint(fields=['user', 'product', 'variant'], nulls_distinct=False,
                                               name='stock_alert_one_per_item')]

    def __str__(self):
        return f'{self.user} waiting for {self.variant or self.product}'


class TermDate(models.Model):
    """When a school term starts; booklist reminders go out before it."""
    name = models.CharField(max_length=60, help_text='e.g. "Term 1 2027"')
    starts_on = models.DateField()
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['starts_on']

    def __str__(self):
        return self.name


class BooklistReminder(models.Model):
    """A parent asked to be reminded about a school's booklists before each term."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='booklist_reminders')
    school = models.ForeignKey('edupedia.School', on_delete=models.CASCADE, related_name='booklist_reminders')
    last_term = models.ForeignKey(TermDate, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'school'], name='booklist_reminder_once')]

    def __str__(self):
        return f'{self.user} for {self.school}'


class Refund(models.Model):
    """Money given back for some or all of an order. Goes to the wallet unless staff choose otherwise."""
    REQUESTED = 'REQUESTED'
    APPROVED = 'APPROVED'
    COMPLETED = 'COMPLETED'
    DECLINED = 'DECLINED'
    STATUS_CHOICES = (
        (REQUESTED, 'Requested'),
        (APPROVED, 'Approved, to be paid'),
        (COMPLETED, 'Refunded'),
        (DECLINED, 'Declined'),
    )
    OPEN_STATES = (REQUESTED, APPROVED)

    WALLET = 'WALLET'
    MOBILE_MONEY = 'MOBILE_MONEY'
    BANK = 'BANK'
    CASH = 'CASH'
    METHOD_CHOICES = (
        (WALLET, 'EduMerc wallet'),
        (MOBILE_MONEY, 'Mobile money'),
        (BANK, 'Bank transfer'),
        (CASH, 'Cash'),
    )

    REASON_CHOICES = (
        ('CHANGED_MIND', 'I changed my mind'),
        ('DAMAGED', 'Item arrived damaged or faulty'),
        ('WRONG_ITEM', 'Wrong item or size'),
        ('NOT_RECEIVED', 'Item not received'),
        ('LATE', 'Delivery took too long'),
        ('OTHER', 'Something else'),
    )

    code = models.CharField(max_length=20, unique=True, default=new_refund_code, editable=False)
    order = models.ForeignKey(Order, related_name='refunds', on_delete=models.PROTECT)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=REQUESTED, db_index=True)
    requested_by = models.CharField(max_length=10, choices=(('customer', 'Customer'), ('staff', 'Staff')),
                                    default='customer')
    reason = models.CharField(max_length=20, choices=REASON_CHOICES, blank=True)
    details = models.TextField(blank=True, help_text="The customer's own words.")

    method = models.CharField(max_length=15, choices=METHOD_CHOICES, default=WALLET)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    include_delivery = models.BooleanField(default=False, help_text='Also give back the delivery fee.')
    restock = models.BooleanField(default=True, help_text='Put the returned items back into stock.')
    payout_details = models.CharField(max_length=255, blank=True,
                                      help_text='Where to send it, e.g. MoMo number or bank account.')
    payout_reference = models.CharField(max_length=100, blank=True,
                                        help_text='Transaction or receipt number of the payout.')
    customer_message = models.TextField(blank=True, help_text='Shown to the customer in the email.')
    decline_reason = models.TextField(blank=True)
    wallet_entry = models.ForeignKey('payments.WalletEntry', on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='+')

    created_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+')

    class Meta:
        ordering = ['-created_at']
        constraints = [
            # One refund in progress per order at a time.
            models.UniqueConstraint(fields=['order'], condition=models.Q(status__in=['REQUESTED', 'APPROVED']),
                                    name='refund_one_open_per_order'),
        ]

    def __str__(self):
        return self.code

    @property
    def is_open(self):
        return self.status in self.OPEN_STATES

    @property
    def items_total(self):
        return sum((line.amount for line in self.items.all()), Decimal('0'))


class RefundItem(models.Model):
    refund = models.ForeignKey(Refund, related_name='items', on_delete=models.CASCADE)
    order_item = models.ForeignKey(OrderItem, related_name='refund_lines', on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    def __str__(self):
        return f'{self.quantity} x {self.order_item.display_title}'


class LibraryItem(models.Model):
    """A download the customer owns (granted when an order with it is paid)."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='library')
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name='library_items')
    order_item = models.ForeignKey(OrderItem, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='library_items')
    granted_at = models.DateTimeField(auto_now_add=True)
    download_count = models.PositiveIntegerField(default=0)
    last_downloaded_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True,
                                      help_text='Set to stop downloads, e.g. after a refund.')
    revoke_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['-granted_at']
        constraints = [models.UniqueConstraint(fields=['user', 'product'], name='library_one_per_product')]

    def __str__(self):
        return f'{self.product} for {self.user}'

    @property
    def is_active(self):
        return self.revoked_at is None


class ClubProduct(models.Model):
    """A product shown on a club's page: the practical kit, or a recommendation."""
    KIT = 'KIT'
    RECOMMENDED = 'RECOMMENDED'
    ROLE_CHOICES = ((KIT, 'Practical kit'), (RECOMMENDED, 'Recommended'))

    club = models.ForeignKey('educlubs.Club', on_delete=models.CASCADE, related_name='shop_links')
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='club_links')
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default=RECOMMENDED)
    note = models.CharField(max_length=255, blank=True, help_text='Shown under the product, e.g. "Needed for week 3".')
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['role', 'position', 'id']
        verbose_name = 'Club product'
        constraints = [models.UniqueConstraint(fields=['club', 'product'], name='club_product_once')]

    def __str__(self):
        return f'{self.product} in {self.club}'


class LessonProduct(models.Model):
    """Something from the shop that a lesson cannot do without. Extras belong in ClubProduct."""
    lesson = models.ForeignKey('educlubs.Lesson', on_delete=models.CASCADE, related_name='shop_links')
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='lesson_links')
    note = models.CharField(max_length=160, blank=True, help_text='What it is for, e.g. "To count the groups".')
    instead = models.CharField(max_length=160, blank=True, help_text='What works just as well at home, e.g. "12 bottle tops".')
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['position', 'id']
        verbose_name = 'Lesson product'
        constraints = [models.UniqueConstraint(fields=['lesson', 'product'], name='lesson_product_once')]

    def __str__(self):
        return f'{self.product} in {self.lesson}'


class Booklist(models.Model):
    """A school's list of what learners need (books, uniform, stationery) for a class and term."""
    TERM_CHOICES = (('1', 'Term 1'), ('2', 'Term 2'), ('3', 'Term 3'))

    school = models.ForeignKey('edupedia.School', on_delete=models.CASCADE, related_name='booklists')
    title = models.CharField(max_length=200, help_text='e.g. "P.5 requirements"')
    level = models.ForeignKey(Level, on_delete=models.SET_NULL, null=True, blank=True, related_name='booklists')
    year = models.PositiveSmallIntegerField(null=True, blank=True)
    term = models.CharField(max_length=1, choices=TERM_CHOICES, blank=True)
    notes = models.TextField(blank=True, help_text='Shown above the list, e.g. what the school provides.')
    is_active = models.BooleanField(default=True)
    position = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['position', 'level__position', 'title']

    def __str__(self):
        return f'{self.school}: {self.title}'


class BooklistItem(models.Model):
    booklist = models.ForeignKey(Booklist, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='booklist_items')
    variant = models.ForeignKey(ProductVariant, on_delete=models.SET_NULL, null=True, blank=True,
                                help_text='Fix a size or option; leave empty to let the parent choose.')
    quantity = models.PositiveIntegerField(default=1)
    is_required = models.BooleanField(default=True)
    note = models.CharField(max_length=255, blank=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['position', 'id']

    def __str__(self):
        return f'{self.quantity} x {self.product}'


class Bundle(models.Model):
    title = models.CharField(max_length=255)
    description = models.TextField()
    products = models.ManyToManyField(Product, related_name='bundles')
    price = models.DecimalField(max_digits=10, decimal_places=2)
    image = models.ImageField(upload_to='bundles/', blank=True, null=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.title

class Wishlist(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='wishlist')
    products = models.ManyToManyField(Product, related_name='wishlisted_by', blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Wishlist for {self.user.username}"
