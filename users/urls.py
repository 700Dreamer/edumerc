from django.urls import path
from rest_framework_simplejwt.views import (
    TokenRefreshView,
)
from .views import GoogleLoginView, MarketingUnsubscribeView, ProfileMeView, ProfileUpdateView, RegisterView
from .email_auth_views import EmailTokenObtainPairView
from .password_views import ForgotPasswordView, ResetPasswordView

urlpatterns = [
    path('login/', EmailTokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('google/', GoogleLoginView.as_view(), name='google_login'),
    path('refresh/', TokenRefreshView.as_view(), name='token_refresh'),
    path('register/', RegisterView.as_view(), name='register'),
    path('password/forgot/', ForgotPasswordView.as_view(), name='password_forgot'),
    path('password/reset/', ResetPasswordView.as_view(), name='password_reset'),
    path('profile/me/', ProfileMeView.as_view(), name='profile_me'),
    path('profile/update/', ProfileUpdateView.as_view(), name='profile_update'),
    path('unsubscribe/', MarketingUnsubscribeView.as_view(), name='marketing_unsubscribe'),
]
