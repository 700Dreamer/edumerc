from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from rest_framework import permissions, serializers, status
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from .accounts import find_by_email, send_password_reset, user_from_reset_link


class PasswordThrottle(AnonRateThrottle):
    scope = 'password'
    rate = '30/hour'


class EmailSerializer(serializers.Serializer):
    email = serializers.EmailField()


class ForgotPasswordView(APIView):
    """
    POST {email}: email a link for choosing a new password.
    The answer is the same whether or not the address has an account, so it can't be used to look people up.
    """
    permission_classes = (permissions.AllowAny,)
    authentication_classes = ()
    throttle_classes = (PasswordThrottle,)

    def post(self, request):
        data = EmailSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        user = find_by_email(data.validated_data['email'])
        if user is not None and user.is_active:
            send_password_reset(user)
        return Response({'detail': 'If that address has an account, a link is on its way.'})


class ResetPasswordView(APIView):
    """POST {uid, token, password}: save the new password and sign in. A link works once."""
    permission_classes = (permissions.AllowAny,)
    authentication_classes = ()
    throttle_classes = (PasswordThrottle,)

    def post(self, request):
        user = user_from_reset_link(str(request.data.get('uid') or ''), str(request.data.get('token') or ''))
        if user is None:
            return Response({'code': 'link_expired', 'detail': 'This link has expired or was already used.'},
                            status=status.HTTP_400_BAD_REQUEST)
        password = str(request.data.get('password') or '')
        try:
            validate_password(password, user)
        except ValidationError as error:
            return Response({'password': error.messages}, status=status.HTTP_400_BAD_REQUEST)
        user.set_password(password)
        user.save(update_fields=['password'])
        refresh = RefreshToken.for_user(user)
        return Response({'refresh': str(refresh), 'access': str(refresh.access_token)})
