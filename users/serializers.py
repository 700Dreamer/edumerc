from rest_framework import serializers
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from .accounts import unique_username
from .models import Profile
from edushop.serializers import CartSerializer, WishlistSerializer

User = get_user_model()

def get_default_avatar_url(username):
    import hashlib
    from urllib.parse import quote
    styles = ['toon-head', 'personas', 'miniavs', 'dylan', 'big-ears', 'avataaars', 'adventurer']
    h = int(hashlib.md5(username.encode('utf-8')).hexdigest(), 16)
    style = styles[h % len(styles)]
    return f"https://api.dicebear.com/10.x/{style}/png?seed={quote(username)}"

def check_chosen_role(role, current=None):
    if role != current and role not in User.PUBLIC_ROLES:
        raise serializers.ValidationError('Choose student, teacher, parent or school.')
    return role

class ProfileSerializer(serializers.ModelSerializer):
    first_name = serializers.ReadOnlyField(source='user.first_name')
    last_name = serializers.ReadOnlyField(source='user.last_name')
    role = serializers.ChoiceField(choices=User.ROLE_CHOICES, source='user.role')
    is_coach = serializers.ReadOnlyField(source='user.is_coach')
    wallet_balance = serializers.DecimalField(source='user.wallet.balance', max_digits=12, decimal_places=2, read_only=True)
    avatar = serializers.SerializerMethodField()

    class Meta:
        model = Profile
        fields = ['bio', 'avatar', 'preferences', 'created_at', 'updated_at', 'first_name', 'last_name', 'role', 'is_coach', 'wallet_balance',
                  'marketing_opt_in', 'marketing_opt_in_at']
        read_only_fields = ['created_at', 'updated_at', 'marketing_opt_in_at']

    def validate_role(self, role):
        return check_chosen_role(role, current=self.instance.user.role if self.instance else None)

    def get_avatar(self, obj):
        if obj.avatar:
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(obj.avatar.url)
            return obj.avatar.url
        return get_default_avatar_url(obj.user.username)

    def update(self, instance, validated_data):
        # Extract user data (nested in source)
        user_data = validated_data.pop('user', {})
        role = user_data.get('role')
        
        # Update user role if provided
        if role:
            instance.user.role = role
            instance.user.save()
            
        if 'marketing_opt_in' in validated_data:
            from notifications.consent import set_marketing
            set_marketing(instance.user, validated_data.pop('marketing_opt_in'))

        # Update profile fields
        return super().update(instance, validated_data)

class UserSerializer(serializers.ModelSerializer):
    profile = ProfileSerializer(read_only=True)
    cart = CartSerializer(read_only=True)
    wishlist = WishlistSerializer(read_only=True)
    # The orders themselves come from the shop's orders endpoint, page by page.
    orders_count = serializers.IntegerField(source='orders.count', read_only=True)

    class Meta:
        model = User
        fields = ['id', 'username', 'email', 'role', 'is_coach', 'profile', 'cart', 'wishlist', 'orders_count']
        read_only_fields = ['id', 'is_coach']

class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True)
    # Left out by the sign-up form; one is made from the person's name
    username = serializers.CharField(required=False, max_length=150)
    marketing_opt_in = serializers.BooleanField(write_only=True, required=False, default=False)

    class Meta:
        model = User
        fields = ['username', 'email', 'password', 'role', 'first_name', 'last_name', 'marketing_opt_in']

    def validate_role(self, role):
        return check_chosen_role(role)

    def validate_username(self, username):
        if User.objects.filter(username__iexact=username).exists():
            raise serializers.ValidationError('That username is taken.')
        return username

    def validate_email(self, email):
        if User.objects.filter(email__iexact=email).exists():
            raise serializers.ValidationError('This email already has an account.', code='email_taken')
        return email

    def validate(self, data):
        person = User(**{field: data.get(field, '') for field in ('username', 'email', 'first_name', 'last_name')})
        try:
            validate_password(data['password'], person)
        except DjangoValidationError as error:
            raise serializers.ValidationError({'password': error.messages})
        return data

    def create(self, validated_data):
        user = User.objects.create_user(
            username=validated_data.get('username') or unique_username(
                validated_data.get('first_name'), validated_data.get('last_name'), validated_data['email']),
            email=validated_data['email'],
            password=validated_data['password'],
            role=validated_data.get('role', 'STUDENT'),
            first_name=validated_data.get('first_name', ''),
            last_name=validated_data.get('last_name', '')
        )
        if validated_data.get('marketing_opt_in'):
            from notifications.consent import set_marketing
            set_marketing(user, True)
        return user
