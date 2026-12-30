from decimal import ROUND_HALF_UP, Decimal

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html

from payments.services import settle_before_retry

from . import orders as order_service
from . import refunds as refund_service
from . import reports
from .catalogue_csv import export_products, import_products, template_csv
from .models import (
    Address, Booklist, BooklistItem, Bundle, Cart, CartItem, Category, ClubProduct, DeliveryZone, Level, LibraryItem,
    Order, OrderItem, OrderStatusEvent, PickupPoint, Product, ProductImage, ProductVariant, Refund, RefundItem,
    BooklistReminder, Coupon, ProductReview, ShopSettings, StockAlert, Subject, TermDate, Wishlist,
)
from . import engagement


# ---------------------------------------------------------------------------
# Catalogue
# ---------------------------------------------------------------------------
@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ['name', 'parent', 'slug', 'product_count', 'position', 'is_active']
    list_editable = ['position', 'is_active']
    list_filter = ['is_active', ('parent', admin.RelatedOnlyFieldListFilter)]
    prepopulated_fields = {'slug': ('name',)}
    search_fields = ['name', 'description']

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('parent').annotate(_products=Count('products'))

    @admin.display(description='Products', ordering='_products')
    def product_count(self, obj):
        return obj._products


@admin.register(Level)
class LevelAdmin(admin.ModelAdmin):
    list_display = ['code', 'name', 'stage', 'position']
    list_editable = ['name', 'stage', 'position']
    list_filter = ['stage']
    search_fields = ['code', 'name']


@admin.register(Subject)
class SubjectAdmin(admin.ModelAdmin):
    list_display = ['name', 'slug', 'position']
    list_editable = ['position']
    prepopulated_fields = {'slug': ('name',)}
    search_fields = ['name']


class ProductVariantInline(admin.TabularInline):
    model = ProductVariant
    extra = 0
    fields = ['name', 'sku', 'price_override', 'stock', 'is_active', 'position']
    verbose_name = 'Size / variant'
    verbose_name_plural = 'Sizes / variants (e.g. uniform sizes). Leave empty for a single item.'


class ProductImageInline(admin.TabularInline):
    model = ProductImage
    extra = 0
    fields = ['thumb', 'image', 'alt', 'position']
    readonly_fields = ['thumb']
    verbose_name_plural = 'More images (gallery)'

    @admin.display(description='')
    def thumb(self, obj):
        if obj.pk and obj.image:
            return format_html('<img src="{}" style="height:56px;border-radius:4px">', obj.image.url)
        return ''


class StockFilter(admin.SimpleListFilter):
    title = 'stock'
    parameter_name = 'stock'

    def lookups(self, request, model_admin):
        return [('out', 'Out of stock'), ('low', f'Low ({settings.SHOP_LOW_STOCK_AT} or fewer)'),
                ('untracked', 'Not tracked')]

    def queryset(self, request, queryset):
        if self.value() == 'untracked':
            return queryset.filter(track_stock=False)
        if self.value() in ('out', 'low'):
            limit = 0 if self.value() == 'out' else settings.SHOP_LOW_STOCK_AT
            tracked = queryset.filter(track_stock=True).annotate(
                _variant_count=Count('variants', filter=Q(variants__is_active=True)),
                _variant_stock=Sum('variants__stock', filter=Q(variants__is_active=True)),
            )
            return tracked.filter(
                Q(_variant_count=0, stock__lte=limit) | Q(_variant_count__gt=0, _variant_stock__lte=limit)
            )
        return queryset


class ProductClubInline(admin.TabularInline):
    model = ClubProduct
    extra = 0
    autocomplete_fields = ['club']
    fields = ['club', 'role', 'note', 'position']
    verbose_name = 'Used in club'
    verbose_name_plural = 'Used in clubs'


class ProductAdminForm(forms.ModelForm):
    class Meta:
        model = Product
        fields = '__all__'

    def clean(self):
        cleaned = super().clean()
        price, compare = cleaned.get('price'), cleaned.get('compare_at_price')
        if compare is not None and price is not None and compare <= price:
            self.add_error('compare_at_price', 'The old price must be higher than the price, or left empty.')
        if cleaned.get('kind') == Product.KIND_DIGITAL and not cleaned.get('file') and not self.instance.file:
            self.add_error('file', 'Digital products need a file to download.')
        return cleaned


class PriceChangeForm(forms.Form):
    percent = forms.DecimalField(
        label='Change prices by (%)', max_digits=5, decimal_places=2, min_value=-90, max_value=500,
        help_text='Positive to raise, negative to lower. Example: 10 raises by 10%, -15 lowers by 15%.',
    )
    keep_old_price = forms.BooleanField(
        required=False, label='Show the current price crossed out (for a sale)',
        help_text='Only applies when lowering prices.',
    )
    round_to = forms.TypedChoiceField(
        choices=[(1, 'Nearest shilling'), (100, 'Nearest 100'), (500, 'Nearest 500'), (1000, 'Nearest 1,000')],
        coerce=int, initial=100,
    )


def low_stock_rows(limit):
    """Products without sizes, and sizes, at or below the low-stock level."""
    rows = []
    plain = Product.objects.filter(track_stock=True, stock__lte=limit) \
        .annotate(sizes=Count('variants', filter=Q(variants__is_active=True))).filter(sizes=0)
    for product in plain.order_by('stock', 'title'):
        rows.append({'key': f'p{product.pk}', 'title': product.title, 'sku': product.sku, 'stock': product.stock,
                     'active': product.is_active, 'url': reverse('admin:edushop_product_change', args=[product.pk])})
    for variant in ProductVariant.objects.filter(is_active=True, product__track_stock=True, stock__lte=limit) \
            .select_related('product').order_by('stock', 'product__title'):
        rows.append({'key': f'v{variant.pk}', 'title': f'{variant.product.title} ({variant.name})',
                     'sku': variant.sku or variant.product.sku, 'stock': variant.stock,
                     'active': variant.product.is_active,
                     'url': reverse('admin:edushop_product_change', args=[variant.product_id])})
    # Customers waiting for a back-in-stock email, so staff can see what to reorder first.
    waiting = {}
    for product_id, variant_id in StockAlert.objects.filter(notified_at__isnull=True) \
            .values_list('product_id', 'variant_id'):
        key = f'v{variant_id}' if variant_id else f'p{product_id}'
        waiting[key] = waiting.get(key, 0) + 1
    for row in rows:
        row['waiting'] = waiting.get(row['key'], 0)
    rows.sort(key=lambda r: (-r['waiting'], r['stock'], r['title']))
    return rows


class CsvImportForm(forms.Form):
    file = forms.FileField(label='CSV file')
    dry_run = forms.BooleanField(required=False, initial=True,
                                 label='Check only (dry run). Untick to save the changes.')


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    form = ProductAdminForm
    change_list_template = 'admin/edushop/product/change_list.html'
    list_display = ['thumb', 'title', 'sku', 'category', 'kind', 'price', 'compare_at_price', 'stock',
                    'stock_status', 'rating', 'is_active', 'is_featured']
    list_display_links = ['thumb', 'title']
    list_editable = ['price', 'compare_at_price', 'stock', 'is_active', 'is_featured']
    list_filter = ['is_active', 'is_featured', 'kind', StockFilter, 'category', 'levels', 'subjects', 'language']
    list_per_page = 50
    search_fields = ['title', 'sku', 'author', 'description', 'variants__sku']
    prepopulated_fields = {'slug': ('title',)}
    filter_horizontal = ['levels', 'subjects']
    autocomplete_fields = []
    inlines = [ProductVariantInline, ProductImageInline, ProductClubInline]
    actions = ['activate', 'deactivate', 'feature', 'unfeature', 'change_prices', 'export_csv']
    save_on_top = True
    fieldsets = [
        (None, {'fields': ['title', 'slug', 'category', 'kind', 'sku', 'is_active', 'is_featured']}),
        ('Price', {'fields': ['price', 'compare_at_price']}),
        ('Stock', {'fields': ['track_stock', 'stock'],
                   'description': 'For products with sizes, stock is set per size below.'}),
        ('Content', {'fields': ['image', 'short_description', 'description', 'author', 'language']}),
        ('Curriculum', {'fields': ['levels', 'subjects']}),
        ('Digital download', {'fields': ['file'], 'classes': ['collapse']}),
    ]

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('category').prefetch_related('variants')

    @admin.display(description='Rating', ordering='rating_avg')
    def rating(self, obj):
        if not obj.rating_count:
            return '—'
        url = reverse('admin:edushop_productreview_changelist') + f'?product__id__exact={obj.pk}'
        return format_html('<a href="{}">{} ★ ({})</a>', url, f'{obj.rating_avg:.1f}', obj.rating_count)

    @admin.display(description='')
    def thumb(self, obj):
        if obj.image:
            return format_html('<img src="{}" style="height:40px;width:40px;object-fit:cover;border-radius:4px">',
                               obj.image.url)
        return '—'

    @admin.display(description='Available')
    def stock_status(self, obj):
        available = obj.available_stock
        if available is None:
            return '∞'
        label = f'{available} (sizes)' if obj.has_variants else str(available)
        color = '#dc2626' if available == 0 else '#d97706' if available <= 5 else '#16a34a'
        return format_html('<b style="color:{}">{}</b>', color, label)

    # --- bulk actions ---------------------------------------------------
    @admin.action(description='Make visible in the shop')
    def activate(self, request, queryset):
        self.message_user(request, f'{queryset.update(is_active=True)} product(s) are now visible.')

    @admin.action(description='Hide from the shop')
    def deactivate(self, request, queryset):
        self.message_user(request, f'{queryset.update(is_active=False)} product(s) hidden.')

    @admin.action(description='Mark as featured')
    def feature(self, request, queryset):
        self.message_user(request, f'{queryset.update(is_featured=True)} product(s) featured.')

    @admin.action(description='Remove from featured')
    def unfeature(self, request, queryset):
        self.message_user(request, f'{queryset.update(is_featured=False)} product(s) no longer featured.')

    @admin.action(description='Change prices by a percentage…')
    def change_prices(self, request, queryset):
        if 'apply' in request.POST:
            form = PriceChangeForm(request.POST)
            if form.is_valid():
                changed = self._apply_price_change(queryset, **form.cleaned_data)
                self.message_user(request, f'Prices changed for {changed} product(s).', messages.SUCCESS)
                return None
        else:
            form = PriceChangeForm()
        return render(request, 'admin/edushop/product/change_prices.html', {
            **self.admin_site.each_context(request),
            'title': 'Change prices', 'form': form, 'products': queryset,
            'opts': self.model._meta, 'action_checkbox_name': admin.helpers.ACTION_CHECKBOX_NAME,
        })

    @staticmethod
    def _apply_price_change(queryset, percent, keep_old_price, round_to):
        factor = 1 + Decimal(percent) / 100
        step = Decimal(round_to)
        changed = 0
        for product in queryset:
            new_price = ((product.price * factor) / step).quantize(Decimal('1'), ROUND_HALF_UP) * step
            new_price = max(new_price, Decimal('0'))
            if percent < 0 and keep_old_price:
                product.compare_at_price = max(product.price, product.compare_at_price or 0)
            product.price = new_price
            if product.compare_at_price is not None and product.compare_at_price <= product.price:
                product.compare_at_price = None
            product.save(update_fields=['price', 'compare_at_price', 'updated_at'])
            for variant in product.variants.exclude(price_override__isnull=True):
                variant.price_override = ((variant.price_override * factor) / step).quantize(
                    Decimal('1'), ROUND_HALF_UP) * step
                variant.save(update_fields=['price_override'])
            changed += 1
        return changed

    @admin.action(description='Export selected to CSV')
    def export_csv(self, request, queryset):
        response = HttpResponse(export_products(queryset), content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="products.csv"'
        return response

    # --- CSV import -----------------------------------------------------
    def get_urls(self):
        return [
            path('restock/', self.admin_site.admin_view(self.restock_view), name='edushop_product_restock'),
            path('import/', self.admin_site.admin_view(self.import_view), name='edushop_product_import'),
            path('import/template/', self.admin_site.admin_view(self.import_template_view),
                 name='edushop_product_import_template'),
        ] + super().get_urls()

    def restock_view(self, request):
        """Low-stock list: type how many arrived next to each item and save once."""
        if not self.has_change_permission(request):
            return redirect('admin:edushop_product_changelist')
        try:
            limit = max(int(request.GET.get('limit', settings.SHOP_LOW_STOCK_AT)), 0)
        except ValueError:
            limit = settings.SHOP_LOW_STOCK_AT
        if request.method == 'POST':
            added, errors = 0, []
            with transaction.atomic():
                for key, value in request.POST.items():
                    if not key.startswith('add_') or not value.strip():
                        continue
                    try:
                        qty = int(value)
                    except ValueError:
                        errors.append(value)
                        continue
                    if qty <= 0:
                        continue
                    kind, pk = key[4], key[5:]
                    model = Product if kind == 'p' else ProductVariant
                    holder = model.objects.select_for_update().filter(pk=pk).first()
                    if holder is None:
                        continue
                    holder.stock += qty
                    holder.save(update_fields=['stock'])
                    added += qty
            if errors:
                self.message_user(request, f'Ignored values that are not whole numbers: {", ".join(errors)}',
                                  messages.WARNING)
            if added:
                self.message_user(request, f'Added {added:,} unit(s) to stock.', messages.SUCCESS)
            return redirect(f"{reverse('admin:edushop_product_restock')}?limit={limit}")
        return render(request, 'admin/edushop/product/restock.html', {
            **self.admin_site.each_context(request),
            'title': 'Low stock and restock', 'opts': self.model._meta, 'rows': low_stock_rows(limit),
            'limit': limit,
        })

    def import_view(self, request):
        if not self.has_add_permission(request) or not self.has_change_permission(request):
            return redirect('admin:edushop_product_changelist')
        result = None
        if request.method == 'POST':
            form = CsvImportForm(request.POST, request.FILES)
            if form.is_valid():
                result = import_products(form.cleaned_data['file'], dry_run=form.cleaned_data['dry_run'])
                if result.ok and not result.dry_run:
                    self.message_user(request, result.summary(), messages.SUCCESS)
                    for row, warning in result.warnings:
                        self.message_user(request, f'Row {row}: {warning}', messages.WARNING)
                    return redirect('admin:edushop_product_changelist')
        else:
            form = CsvImportForm()
        return render(request, 'admin/edushop/product/import.html', {
            **self.admin_site.each_context(request),
            'title': 'Import products from CSV', 'form': form, 'result': result, 'opts': self.model._meta,
            'template_url': reverse('admin:edushop_product_import_template'),
        })

    def import_template_view(self, request):
        response = HttpResponse(template_csv(), content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="products-template.csv"'
        return response


# ---------------------------------------------------------------------------
# Carts, orders, bundles, wishlists
# ---------------------------------------------------------------------------
class CartItemInline(admin.TabularInline):
    model = CartItem
    extra = 0
    fields = ['product', 'variant', 'quantity', 'unit_price', 'price_seen', 'added_at']
    readonly_fields = fields
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Cart)
class CartAdmin(admin.ModelAdmin):
    """Customer carts, for support and follow-up. Read-only: customers manage their own carts."""
    list_display = ['user', 'item_count', 'cart_total', 'updated_at']
    search_fields = ['user__username', 'user__email']
    readonly_fields = ['user', 'created_at', 'updated_at']
    date_hierarchy = 'updated_at'
    inlines = [CartItemInline]

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('user').annotate(
            _items=Sum('items__quantity'), _lines=Count('items'))

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description='Items', ordering='_items')
    def item_count(self, obj):
        return obj._items or 0

    @admin.display(description='Total (UGX)')
    def cart_total(self, obj):
        return f"{sum(i.unit_price * i.quantity for i in obj.items.select_related('product', 'variant')):,.0f}"


# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------
@admin.register(DeliveryZone)
class DeliveryZoneAdmin(admin.ModelAdmin):
    list_display = ['name', 'fee', 'free_over', 'eta', 'position', 'is_active', 'order_count']
    list_editable = ['fee', 'free_over', 'eta', 'position', 'is_active']
    list_filter = ['is_active']
    search_fields = ['name', 'description']

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_orders=Count('orders'))

    @admin.display(description='Orders', ordering='_orders')
    def order_count(self, obj):
        return obj._orders


@admin.register(PickupPoint)
class PickupPointAdmin(admin.ModelAdmin):
    list_display = ['name', 'address', 'opening_hours', 'fee', 'position', 'is_active']
    list_editable = ['fee', 'position', 'is_active']
    list_filter = ['is_active']


@admin.register(ShopSettings)
class ShopSettingsAdmin(admin.ModelAdmin):
    """One row of shop-wide options; the list page opens it directly."""
    fieldsets = [
        ('Delivery to schools', {'fields': ['school_delivery_enabled', 'school_delivery_fee',
                                            'school_delivery_free_over', 'school_delivery_eta']}),
        ('Unpaid orders', {'fields': ['order_hold_minutes']}),
    ]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        obj = ShopSettings.load()
        return redirect('admin:edushop_shopsettings_change', obj.pk)


@admin.register(Address)
class AddressAdmin(admin.ModelAdmin):
    list_display = ['recipient_name', 'user', 'zone', 'address_line', 'phone', 'is_default']
    list_filter = [('zone', admin.RelatedOnlyFieldListFilter)]
    search_fields = ['recipient_name', 'phone', 'address_line', 'user__email', 'user__username']
    raw_id_fields = ['user']


# ---------------------------------------------------------------------------
# Orders
# ---------------------------------------------------------------------------
class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    fields = ['display_title', 'sku', 'kind', 'quantity', 'price', 'line_total_display', 'fulfilment_status']
    readonly_fields = fields
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description='Item')
    def display_title(self, obj):
        return obj.display_title

    @admin.display(description='Line total')
    def line_total_display(self, obj):
        return f'{obj.line_total:,.0f}'


class OrderEventInline(admin.TabularInline):
    model = OrderStatusEvent
    extra = 0
    verbose_name_plural = 'Timeline'
    fields = ['created_at', 'from_status', 'to_status', 'actor_type', 'actor', 'note']
    readonly_fields = fields
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


STATUS_COLOURS = {
    Order.PENDING_PAYMENT: '#b45309', Order.PAID: '#0369a1', Order.PROCESSING: '#6d28d9',
    Order.READY_FOR_PICKUP: '#0e7490', Order.OUT_FOR_DELIVERY: '#0e7490', Order.DELIVERED: '#15803d',
    Order.COMPLETED: '#15803d', Order.CANCELLED: '#64748b',
}

# Staff moves orders along these steps (labels for the buttons and bulk actions).
STAFF_STEPS = [
    (Order.PROCESSING, 'Mark as being prepared'),
    (Order.READY_FOR_PICKUP, 'Mark as ready for pickup'),
    (Order.OUT_FOR_DELIVERY, 'Mark as out for delivery'),
    (Order.DELIVERED, 'Mark as delivered / collected'),
    (Order.COMPLETED, 'Mark as completed'),
]


def _bulk_step(to_status, label):
    def action(modeladmin, request, queryset):
        moved, refused = 0, []
        for order in queryset:
            try:
                with transaction.atomic():
                    locked = Order.objects.select_for_update().get(pk=order.pk)
                    order_service.transition(locked, to_status, actor=request.user, actor_type='staff')
                moved += 1
            except order_service.OrderError:
                refused.append(order.code)
        if moved:
            modeladmin.message_user(request, f'{moved} order(s) updated.', messages.SUCCESS)
        if refused:
            modeladmin.message_user(request, f'Not changed (not allowed from their current status): '
                                             f'{", ".join(refused)}', messages.WARNING)
    action.__name__ = f'mark_{to_status.lower()}'
    action.short_description = label
    return action


ORDER_QUEUES = [
    ('to_prepare', 'To prepare', Q(status=Order.PAID)),
    ('preparing', 'Being prepared', Q(status=Order.PROCESSING)),
    ('ready', 'Waiting for collection', Q(status=Order.READY_FOR_PICKUP)),
    ('out', 'Out for delivery', Q(status=Order.OUT_FOR_DELIVERY)),
    ('attention', 'Needs attention', Q(needs_attention=True) & ~Q(status=Order.CANCELLED)),
    ('refunds', 'Refund in progress', Q(refunds__status__in=Refund.OPEN_STATES)),
    ('unpaid', 'Awaiting payment', Q(status=Order.PENDING_PAYMENT)),
]


def stuck_order_ids():
    from .jobs import STUCK_AFTER, last_change
    now = timezone.now()
    return [order.pk for order in Order.objects.filter(status__in=STUCK_AFTER).prefetch_related('events')
            if now - last_change(order) >= STUCK_AFTER[order.status]]


class QueueFilter(admin.SimpleListFilter):
    """The work queues staff go through, with how many orders are in each."""
    title = 'queue'
    parameter_name = 'queue'

    def lookups(self, request, model_admin):
        counts = Order.objects.aggregate(**{key: Count('id', filter=q, distinct=True) for key, _, q in ORDER_QUEUES})
        options = [(key, f'{label} ({counts[key]})') for key, label, _ in ORDER_QUEUES]
        options.insert(4, ('stuck', f'Stuck ({len(stuck_order_ids())})'))
        return options

    def queryset(self, request, queryset):
        if self.value() == 'stuck':
            return queryset.filter(pk__in=stuck_order_ids())
        for key, _, q in ORDER_QUEUES:
            if self.value() == key:
                return queryset.filter(q).distinct()
        return queryset


class RefundInline(admin.TabularInline):
    model = Refund
    extra = 0
    fields = ['refund_link', 'status', 'amount', 'method', 'reason', 'created_at', 'completed_at']
    readonly_fields = fields
    can_delete = False
    show_change_link = False

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description='Refund')
    def refund_link(self, obj):
        return format_html('<a href="{}">{}</a>', reverse('admin:edushop_refund_change', args=[obj.pk]), obj.code)


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    change_form_template = 'admin/edushop/order/change_form.html'
    list_display = ['code', 'customer', 'status_badge', 'total_display', 'delivery_summary', 'created_at',
                    'attention_flag']
    list_filter = [QueueFilter, 'status', 'delivery_method', ('delivery_zone', admin.RelatedOnlyFieldListFilter),
                   ('coupon', admin.RelatedOnlyFieldListFilter)]
    search_fields = ['code', 'user__email', 'user__username', 'contact_phone', 'recipient_name', 'recipient_phone',
                     'learner_name', 'transaction__merchant_reference']
    date_hierarchy = 'created_at'
    list_select_related = ['user', 'delivery_zone']
    inlines = [OrderItemInline, RefundInline, OrderEventInline]
    actions = [_bulk_step(to, label) for to, label in STAFF_STEPS] + ['cancel_unpaid']
    fieldsets = [
        (None, {'fields': ['code', 'user', 'status', 'needs_attention', 'staff_note']}),
        ('Money', {'fields': ['subtotal', 'delivery_fee', 'discount_total', 'coupon_code', 'total_price', 'wallet_applied',
                              'refunded_total', 'transaction', 'payment_attempts_display']}),
        ('Contact', {'fields': ['contact_name', 'contact_phone', 'contact_email']}),
        ('Delivery', {'fields': ['delivery_method', 'delivery_place', 'recipient_name', 'recipient_phone',
                                 'address_line', 'landmark', 'school', 'learner_name', 'learner_class',
                                 'delivery_eta', 'notes']}),
        ('Dates', {'fields': ['created_at', 'hold_expires_at', 'paid_at', 'delivered_at', 'completed_at',
                              'cancelled_at', 'cancel_reason', 'stock_held']}),
    ]

    def get_readonly_fields(self, request, obj=None):
        # Only the staff note and the attention flag are edited directly; status moves through the buttons.
        editable = {'needs_attention', 'staff_note'}
        names = [f for fs in self.fieldsets for f in fs[1]['fields']]
        return [f for f in names if f not in editable]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description='Customer', ordering='user__email')
    def customer(self, obj):
        return obj.contact_name or obj.user.get_username()

    @admin.display(description='Status', ordering='status')
    def status_badge(self, obj):
        return format_html('<b style="color:{}">{}</b>', STATUS_COLOURS.get(obj.status, '#334155'),
                           obj.get_status_display())

    @admin.display(description='Total (UGX)', ordering='total_price')
    def total_display(self, obj):
        return f'{obj.total_price:,.0f}'

    @admin.display(description='Delivery')
    def delivery_summary(self, obj):
        if obj.delivery_method == Order.NO_DELIVERY:
            return 'Downloads only'
        return f'{obj.get_delivery_method_display()}: {obj.delivery_place}'

    @admin.display(description='⚠', boolean=True, ordering='needs_attention')
    def attention_flag(self, obj):
        return obj.needs_attention

    @admin.display(description='Payment attempts')
    def payment_attempts_display(self, obj):
        rows = [f'{t.merchant_reference} · {t.status} · {t.amount:,.0f}' + (f' · {t.payment_method}'
                if t.payment_method else '') for t in obj.payment_attempts.order_by('-created_at')]
        return format_html('<br>'.join(['{}'] * len(rows)), *rows) if rows else '—'

    @admin.action(description='Cancel unpaid orders (release stock, return wallet part)')
    def cancel_unpaid(self, request, queryset):
        cancelled, refused = 0, []
        for order in queryset:
            if order.status != Order.PENDING_PAYMENT or settle_before_retry(order.transaction):
                refused.append(order.code)
                continue
            order_service.cancel_unpaid(order, reason='Cancelled by staff.', actor=request.user, actor_type='staff')
            cancelled += 1
        if cancelled:
            self.message_user(request, f'{cancelled} order(s) cancelled.', messages.SUCCESS)
        if refused:
            self.message_user(request, f'Not cancelled (paid or not awaiting payment): {", ".join(refused)}',
                              messages.WARNING)

    def get_urls(self):
        return [
            path('reports/', self.admin_site.admin_view(self.reports_view), name='edushop_reports'),
            path('<int:pk>/move/', self.admin_site.admin_view(self.move_view), name='edushop_order_move'),
            path('<int:pk>/start-refund/', self.admin_site.admin_view(self.start_refund_view),
                 name='edushop_order_start_refund'),
        ] + super().get_urls()

    def start_refund_view(self, request, pk):
        """Open a refund for everything not yet refunded; staff adjust it on the refund page."""
        if request.method != 'POST' or not self.has_change_permission(request):
            return redirect('admin:edushop_order_change', pk)
        order = Order.objects.get(pk=pk)
        remaining = refund_service.remaining_quantities(order)
        try:
            refund = refund_service.start_by_staff(
                order, request.user, lines=[{'item': k, 'quantity': v} for k, v in remaining.items() if v],
                include_delivery=False, details=request.POST.get('note', '').strip())
        except order_service.OrderError as error:
            self.message_user(request, error.message, messages.ERROR)
            return redirect('admin:edushop_order_change', pk)
        self.message_user(request, f'Refund {refund.code} opened. Choose what to refund and how, then approve it.',
                          messages.INFO)
        return redirect('admin:edushop_refund_change', refund.pk)

    def reports_view(self, request):
        first, last, label = reports.resolve_range(request.GET.get('range'), request.GET.get('start'),
                                                   request.GET.get('end'))
        report = reports.build(first, last)
        export = request.GET.get('export')
        if export in reports.EXPORTS:
            title, body = reports.to_csv(report, export)
            response = HttpResponse(body, content_type='text/csv; charset=utf-8')
            response['Content-Disposition'] = (f'attachment; filename="edumerc-{export}-{first:%Y%m%d}-'
                                               f'{last:%Y%m%d}.csv"')
            return response
        return render(request, 'admin/edushop/reports.html', {
            **self.admin_site.each_context(request),
            'title': 'Shop reports', 'opts': self.model._meta, 'report': report, 'range_label': label,
            'presets': reports.PRESETS, 'current': request.GET.get('range') or ('' if request.GET.get('start')
                                                                                else '30d'),
            'query': request.GET.urlencode(), 'exports': reports.EXPORTS,
        })

    def move_view(self, request, pk):
        """POST {to, note}: move one order to its next status from the order page."""
        if request.method != 'POST' or not self.has_change_permission(request):
            return redirect('admin:edushop_order_change', pk)
        to_status, note = request.POST.get('to', ''), request.POST.get('note', '').strip()
        try:
            with transaction.atomic():
                order = Order.objects.select_for_update().get(pk=pk)
                if to_status == Order.CANCELLED:
                    if settle_before_retry(order.transaction):
                        raise order_service.OrderError('This order has just been paid, so it was not cancelled.')
                    order = order_service.cancel_unpaid(order, reason=note or 'Cancelled by staff.',
                                                        actor=request.user, actor_type='staff')
                else:
                    order_service.transition(order, to_status, actor=request.user, actor_type='staff', note=note)
            self.message_user(request, f'Order {order.code} is now "{order.get_status_display()}".', messages.SUCCESS)
        except order_service.OrderError as error:
            self.message_user(request, error.message, messages.ERROR)
        return redirect('admin:edushop_order_change', pk)

    def change_view(self, request, object_id, form_url='', extra_context=None):
        order = Order.objects.filter(pk=object_id).first()
        steps = []
        if order:
            labels = dict(STAFF_STEPS)
            steps = [(to, labels[to]) for to in labels if order_service.can_transition(order, to)]
            if order.delivery_method != Order.PICKUP:
                steps = [s for s in steps if s[0] != Order.READY_FOR_PICKUP]
            else:
                steps = [s for s in steps if s[0] != Order.OUT_FOR_DELIVERY]
            if order.status == Order.PENDING_PAYMENT:
                steps.append((Order.CANCELLED, 'Cancel (not paid)'))
        refund_open = refund_service.open_refund(order) if order else None
        can_refund = bool(order and order.status in refund_service.REFUNDABLE_STATES and not refund_open
                          and order.refundable_total > 0)
        extra_context = {**(extra_context or {}), 'order_steps': steps, 'refund_open': refund_open,
                         'can_refund': can_refund}
        return super().change_view(request, object_id, form_url, extra_context)


REFUND_COLOURS = {Refund.REQUESTED: '#b45309', Refund.APPROVED: '#0369a1', Refund.COMPLETED: '#15803d',
                  Refund.DECLINED: '#64748b'}


class RefundItemInline(admin.TabularInline):
    model = RefundItem
    extra = 0
    fields = ['order_item', 'quantity', 'amount']
    readonly_fields = fields
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Refund)
class RefundAdmin(admin.ModelAdmin):
    change_form_template = 'admin/edushop/refund/change_form.html'
    list_display = ['code', 'order_link', 'customer', 'status_badge', 'amount_display', 'method', 'reason',
                    'requested_by', 'created_at']
    list_filter = ['status', 'method', 'requested_by', 'reason']
    search_fields = ['code', 'order__code', 'order__user__email', 'order__contact_phone', 'payout_reference']
    list_select_related = ['order__user']
    date_hierarchy = 'created_at'
    inlines = [RefundItemInline]
    fields = ['code', 'order_link', 'status', 'requested_by', 'reason', 'details', 'amount', 'include_delivery',
              'method', 'restock', 'payout_details', 'payout_reference', 'customer_message', 'decline_reason',
              'created_at', 'decided_at', 'decided_by', 'completed_at']

    def get_readonly_fields(self, request, obj=None):
        # Every decision goes through the panel below, so the refund rules always apply.
        return self.fields

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description='Order', ordering='order__code')
    def order_link(self, obj):
        return format_html('<a href="{}">{}</a>', reverse('admin:edushop_order_change', args=[obj.order_id]),
                           obj.order.code)

    @admin.display(description='Customer', ordering='order__user__email')
    def customer(self, obj):
        return obj.order.contact_name or obj.order.user.get_username()

    @admin.display(description='Status', ordering='status')
    def status_badge(self, obj):
        return format_html('<b style="color:{}">{}</b>', REFUND_COLOURS.get(obj.status, '#334155'),
                           obj.get_status_display())

    @admin.display(description='Amount (UGX)', ordering='amount')
    def amount_display(self, obj):
        return f'{obj.amount:,.0f}'

    def get_urls(self):
        return [path('<int:pk>/decide/', self.admin_site.admin_view(self.decide_view),
                     name='edushop_refund_decide')] + super().get_urls()

    def decide_view(self, request, pk):
        if request.method != 'POST' or not self.has_change_permission(request):
            return redirect('admin:edushop_refund_change', pk)
        refund = Refund.objects.select_related('order').get(pk=pk)
        action, data = request.POST.get('action'), request.POST
        try:
            if action == 'approve':
                lines = [{'item': item.pk, 'quantity': data.get(f'qty_{item.pk}', 0) or 0}
                         for item in refund.order.items.all()]
                amount = data.get('amount', '').replace(',', '').strip() or None
                refund = refund_service.approve(
                    refund, request.user, lines=lines, include_delivery=bool(data.get('include_delivery')),
                    amount=amount, method=data.get('method', Refund.WALLET), restock=bool(data.get('restock')),
                    payout_details=data.get('payout_details', ''), customer_message=data.get('customer_message', ''))
                done = ('refunded to the wallet' if refund.status == Refund.COMPLETED
                        else 'approved. Record the payout reference once you have sent the money')
                self.message_user(request, f'Refund {refund.code} {done}.', messages.SUCCESS)
            elif action == 'paid':
                refund = refund_service.mark_paid(refund, request.user, reference=data.get('reference', ''))
                self.message_user(request, f'Refund {refund.code} marked as paid. The customer has been emailed.',
                                  messages.SUCCESS)
            elif action == 'decline':
                refund = refund_service.decline(refund, request.user, reason=data.get('decline_reason', ''))
                self.message_user(request, f'Refund {refund.code} declined. The customer has been emailed.',
                                  messages.SUCCESS)
        except (order_service.OrderError, ArithmeticError, ValueError) as error:
            self.message_user(request, getattr(error, 'message', None) or 'Enter a valid amount.', messages.ERROR)
        return redirect('admin:edushop_refund_change', pk)

    def change_view(self, request, object_id, form_url='', extra_context=None):
        refund = Refund.objects.select_related('order').filter(pk=object_id).first()
        context = {}
        if refund:
            order = refund.order
            remaining = refund_service.remaining_quantities(order, exclude=refund)
            chosen = {line.order_item_id: line.quantity for line in refund.items.all()}
            downloaded = refund_service.downloaded_product_ids(order)
            context = {
                'refund': refund,
                'order': order,
                'lines': [{'item': item, 'available': remaining.get(item.pk, 0), 'chosen': chosen.get(item.pk, 0),
                           'downloaded': item.kind == Product.KIND_DIGITAL and item.product_id in downloaded}
                          for item in order.items.all()],
                'delivery_fee': order.delivery_fee,
                'delivery_already_refunded': refund_service.delivery_fee_refunded(order),
                'max_refund': order.refundable_total,
                'methods': Refund.METHOD_CHOICES,
                # Nothing on a refund is edited directly, so the usual save buttons are hidden.
                'show_save': False, 'show_save_and_continue': False, 'show_save_and_add_another': False,
                'show_delete': False,
            }
        return super().change_view(request, object_id, form_url, {**(extra_context or {}), **context})


@admin.register(Bundle)
class BundleAdmin(admin.ModelAdmin):
    list_display = ['title', 'price', 'is_active']
    filter_horizontal = ['products']


@admin.register(Wishlist)
class WishlistAdmin(admin.ModelAdmin):
    list_display = ['user', 'updated_at']
    filter_horizontal = ['products']


# ---------------------------------------------------------------------------
# Downloads, club links, booklists
# ---------------------------------------------------------------------------

@admin.register(LibraryItem)
class LibraryItemAdmin(admin.ModelAdmin):
    list_display = ['product', 'user', 'order_link', 'granted_at', 'download_count', 'last_downloaded_at', 'active']
    list_filter = [('revoked_at', admin.EmptyFieldListFilter), 'granted_at']
    search_fields = ['user__email', 'user__username', 'product__title', 'order_item__order__code']
    autocomplete_fields = ['user', 'product']
    readonly_fields = ['order_item', 'granted_at', 'download_count', 'last_downloaded_at']
    fields = ['user', 'product', 'order_item', 'granted_at', 'download_count', 'last_downloaded_at',
              'revoked_at', 'revoke_reason']
    actions = ['revoke', 'restore']

    @admin.display(description='Order')
    def order_link(self, obj):
        order = obj.order_item.order if obj.order_item_id else None
        if not order:
            return 'Granted by staff'
        return format_html('<a href="{}">{}</a>', reverse('admin:edushop_order_change', args=[order.pk]), order.code)

    @admin.display(description='Active', boolean=True, ordering='revoked_at')
    def active(self, obj):
        return obj.is_active

    @admin.action(description='Stop downloads (revoke)')
    def revoke(self, request, queryset):
        from django.utils import timezone
        count = queryset.filter(revoked_at__isnull=True).update(revoked_at=timezone.now(),
                                                                revoke_reason='Revoked by staff.')
        self.message_user(request, f'{count} download(s) revoked.', messages.SUCCESS)

    @admin.action(description='Allow downloads again')
    def restore(self, request, queryset):
        count = queryset.exclude(revoked_at=None).update(revoked_at=None, revoke_reason='')
        self.message_user(request, f'{count} download(s) restored.', messages.SUCCESS)


@admin.register(ClubProduct)
class ClubProductAdmin(admin.ModelAdmin):
    list_display = ['product', 'club', 'role', 'note', 'position']
    list_editable = ['role', 'position']
    list_filter = ['role', 'club']
    search_fields = ['product__title', 'club__name']
    autocomplete_fields = ['club', 'product']


class BooklistItemInline(admin.TabularInline):
    model = BooklistItem
    extra = 1
    autocomplete_fields = ['product']
    fields = ['product', 'variant', 'quantity', 'is_required', 'note', 'position']

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'variant':
            kwargs['queryset'] = ProductVariant.objects.select_related('product').filter(is_active=True) \
                .order_by('product__title', 'position', 'name')
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(Booklist)
class BooklistAdmin(admin.ModelAdmin):
    list_display = ['title', 'school', 'level', 'year', 'term', 'items', 'is_active', 'updated_at']
    list_editable = ['is_active']
    list_filter = ['is_active', 'year', 'term', 'level']
    search_fields = ['title', 'school__name']
    autocomplete_fields = ['school']
    inlines = [BooklistItemInline]
    actions = ['duplicate']

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('school', 'level').annotate(_items=Count('items'))

    @admin.display(description='Items', ordering='_items')
    def items(self, obj):
        return obj._items

    @admin.action(description='Copy for a new term (inactive copy you can edit)')
    def duplicate(self, request, queryset):
        for booklist in queryset:
            items = list(booklist.items.all())
            booklist.pk = None
            booklist.title = f'{booklist.title} (copy)'
            booklist.is_active = False
            booklist.save()
            for item in items:
                item.pk = None
                item.booklist = booklist
                item.save()
        self.message_user(request, f'{queryset.count()} booklist(s) copied. The copies are inactive until you '
                                   'tick "Is active".', messages.SUCCESS)


# ---------------------------------------------------------------------------
# Coupons, reviews, back-in-stock, booklist reminders
# ---------------------------------------------------------------------------
@admin.register(Coupon)
class CouponAdmin(admin.ModelAdmin):
    list_display = ['code', 'offer', 'min_subtotal', 'window', 'used', 'is_active']
    list_editable = ['is_active']
    list_filter = ['is_active', 'kind', 'first_order_only']
    search_fields = ['code', 'description']
    filter_horizontal = ['categories', 'clubs', 'schools']
    readonly_fields = ['usage_summary']
    fieldsets = [
        (None, {'fields': ['code', 'description', 'is_active']}),
        ('Discount', {'fields': ['kind', 'value', 'max_discount', 'min_subtotal'],
                      'description': 'Percentage: e.g. 10 for 10% off, with an optional cap. Fixed amount: UGX off '
                                     'the eligible items. Free delivery: takes the delivery fee off.'}),
        ('When and how often', {'fields': ['starts_at', 'ends_at', 'usage_limit', 'per_customer_limit',
                                           'first_order_only']}),
        ('Only for', {'fields': ['categories', 'clubs', 'schools'],
                      'description': 'Leave all empty for the whole shop. Categories include the ones below them. '
                                     'Schools: only for orders delivered to that school.'}),
        ('Use so far', {'fields': ['usage_summary']}),
    ]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _used=Count('orders', filter=Q(orders__status__in=Order.PAID_STATES + (Order.REFUNDED,))))

    @admin.display(description='Offer')
    def offer(self, obj):
        from .coupons import describe
        return describe(obj)

    @admin.display(description='Runs')
    def window(self, obj):
        fmt = lambda d: timezone.localtime(d).strftime('%d %b %Y') if d else ''  # noqa: E731
        if not obj.starts_at and not obj.ends_at:
            return 'Always'
        return f'{fmt(obj.starts_at) or "now"} – {fmt(obj.ends_at) or "no end"}'

    @admin.display(description='Paid orders', ordering='_used')
    def used(self, obj):
        limit = f' / {obj.usage_limit}' if obj.usage_limit else ''
        url = reverse('admin:edushop_order_changelist') + f'?coupon__id__exact={obj.pk}'
        return format_html('<a href="{}">{}{}</a>', url, obj._used, limit)

    @admin.display(description='Orders with this code')
    def usage_summary(self, obj):
        if not obj.pk:
            return '—'
        paid = obj.orders.filter(status__in=Order.PAID_STATES + (Order.REFUNDED,))
        stats = paid.aggregate(n=Count('id'), discount=Sum('discount_total'), sales=Sum('total_price'))
        if not stats['n']:
            return 'Not used yet.'
        return (f'{stats["n"]} paid order{"s" if stats["n"] != 1 else ""}, UGX {stats["sales"]:,.0f} in sales, '
                f'UGX {stats["discount"]:,.0f} given in discounts.')


@admin.register(ProductReview)
class ProductReviewAdmin(admin.ModelAdmin):
    list_display = ['created_at', 'product', 'stars', 'short_text', 'customer', 'status', 'has_reply']
    list_display_links = ['created_at', 'short_text']
    list_filter = ['status', 'rating', ('product', admin.RelatedOnlyFieldListFilter)]
    search_fields = ['product__title', 'title', 'body', 'user__email', 'user__first_name', 'user__last_name']
    list_select_related = ['product', 'user']
    readonly_fields = ['product', 'user', 'order_item', 'rating', 'title', 'body', 'created_at', 'updated_at',
                       'replied_at']
    fields = ['product', 'user', 'order_item', 'rating', 'title', 'body', 'status', 'moderation_note',
              'staff_reply', 'replied_at', 'created_at', 'updated_at']
    actions = ['publish', 'unpublish']

    def has_add_permission(self, request):
        return False

    @admin.display(description='Rating', ordering='rating')
    def stars(self, obj):
        return '★' * obj.rating + '☆' * (5 - obj.rating)

    @admin.display(description='Review')
    def short_text(self, obj):
        text = obj.title or obj.body or '(stars only)'
        return text[:70] + ('…' if len(text) > 70 else '')

    @admin.display(description='Customer')
    def customer(self, obj):
        return obj.user.get_full_name() or obj.user.email or obj.user.username

    @admin.display(description='Reply', boolean=True)
    def has_reply(self, obj):
        return bool(obj.staff_reply)

    def save_model(self, request, obj, form, change):
        old = ProductReview.objects.filter(pk=obj.pk).values('status', 'staff_reply').first() or {}
        reply_changed = (obj.staff_reply or '').strip() != (old.get('staff_reply') or '').strip()
        new_reply = obj.staff_reply
        obj.staff_reply = old.get('staff_reply', '')
        super().save_model(request, obj, form, change)
        engagement.refresh_rating(obj.product)
        if reply_changed:
            engagement.reply(obj, new_reply)
        elif old.get('status') != obj.status == ProductReview.APPROVED and obj.staff_reply and not obj.replied_at:
            engagement.reply(obj, obj.staff_reply)

    @admin.action(description='Publish the selected reviews')
    def publish(self, request, queryset):
        for review in queryset.select_related('product'):
            engagement.moderate(review, ProductReview.APPROVED, request.user)
        self.message_user(request, f'{queryset.count()} review(s) published.')

    @admin.action(description="Don't publish the selected reviews")
    def unpublish(self, request, queryset):
        for review in queryset.select_related('product'):
            engagement.moderate(review, ProductReview.REJECTED, request.user)
        self.message_user(request, f'{queryset.count()} review(s) hidden.')


class WaitingFilter(admin.SimpleListFilter):
    title = 'state'
    parameter_name = 'state'

    def lookups(self, request, model_admin):
        return [('waiting', 'Waiting'), ('emailed', 'Emailed')]

    def queryset(self, request, queryset):
        if self.value() == 'waiting':
            return queryset.filter(notified_at__isnull=True)
        if self.value() == 'emailed':
            return queryset.filter(notified_at__isnull=False)
        return queryset


@admin.register(StockAlert)
class StockAlertAdmin(admin.ModelAdmin):
    """Read-only: who is waiting for what. Emails go out by themselves when stock comes back."""
    list_display = ['created_at', 'product', 'variant', 'user', 'notified_at']
    list_filter = [WaitingFilter]
    search_fields = ['product__title', 'user__email']
    list_select_related = ['product', 'variant', 'user']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(TermDate)
class TermDateAdmin(admin.ModelAdmin):
    list_display = ['name', 'starts_on', 'reminders_from', 'is_active']
    list_editable = ['starts_on', 'is_active']

    @admin.display(description='Booklist reminders go out')
    def reminders_from(self, obj):
        from datetime import timedelta
        return (obj.starts_on - timedelta(days=engagement.BOOKLIST_REMIND_DAYS)).strftime('%a %d %b %Y')


@admin.register(BooklistReminder)
class BooklistReminderAdmin(admin.ModelAdmin):
    list_display = ['created_at', 'user', 'school', 'last_term']
    list_filter = ['school']
    search_fields = ['user__email', 'school__name']
    list_select_related = ['user', 'school', 'last_term']

    def has_add_permission(self, request):
        return False
