from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .engagement_views import (
    BooklistReminderView, CartCouponView, ProductReviewsView, StockAlertView,
)
from .views import (
    AddressViewSet, BooklistViewSet, BundleViewSet, ClubProductsView, DownloadFileView, LibraryViewSet, CartAcceptPricesView, CheckoutOptionsView, CheckoutQuoteView, CheckoutView, CartItemsView, CartItemView, CartView, CategoryViewSet, LegacyAddItemView, LevelViewSet, OrderViewSet, ProductViewSet, SubjectViewSet,
    WishlistViewSet,
)

router = DefaultRouter()
router.register(r'categories', CategoryViewSet, basename='category')
router.register(r'products', ProductViewSet, basename='product')
router.register(r'orders', OrderViewSet, basename='order')
router.register(r'addresses', AddressViewSet, basename='address')
router.register(r'bundles', BundleViewSet, basename='bundle')
router.register(r'wishlist', WishlistViewSet, basename='wishlist')
router.register(r'levels', LevelViewSet, basename='shop-level')
router.register(r'library', LibraryViewSet, basename='library')
router.register(r'booklists', BooklistViewSet, basename='booklist')
router.register(r'subjects', SubjectViewSet, basename='shop-subject')

urlpatterns = [
    path('cart/', CartView.as_view(), name='cart'),
    path('cart/items/', CartItemsView.as_view(), name='cart-items'),
    path('cart/items/<int:pk>/', CartItemView.as_view(), name='cart-item'),
    path('checkout/', CheckoutView.as_view(), name='checkout'),
    path('checkout/options/', CheckoutOptionsView.as_view(), name='checkout-options'),
    path('checkout/quote/', CheckoutQuoteView.as_view(), name='checkout-quote'),
    path('files/<str:token>/', DownloadFileView.as_view(), name='download-file'),
    path('clubs/<int:club_id>/products/', ClubProductsView.as_view(), name='club-products'),
    path('cart/accept-prices/', CartAcceptPricesView.as_view(), name='cart-accept-prices'),
    path('cart/coupon/', CartCouponView.as_view(), name='cart-coupon'),
    path('products/<str:pk>/reviews/', ProductReviewsView.as_view(), name='product-reviews'),
    path('products/<str:pk>/stock-alert/', StockAlertView.as_view(), name='product-stock-alert'),
    path('booklist-reminders/', BooklistReminderView.as_view(), name='booklist-reminders'),
    # Older name for adding to the cart, kept for existing clients.
    path('cart/add_item/', LegacyAddItemView.as_view(), name='cart-add-item'),
    path('', include(router.urls)),
]
