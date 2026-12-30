import graphene
from graphene_django import DjangoObjectType
from graphene.types.generic import GenericScalar
from django.contrib.auth import get_user_model
from .access import is_member
from .learning import curriculum
from .models import Section, Level, Subject
from .club_models import Club, Note, RoleModel, PracticalProject, DiscussionMessage

User = get_user_model()

def get_authenticated_user(context):
    if not context:
        return None
    user = getattr(context, 'user', None)
    if user and not user.is_anonymous:
        return user
    
    # Try parsing JWT token from Authorization header
    auth_header = None
    if hasattr(context, 'headers'):
        auth_header = context.headers.get('Authorization')
    if not auth_header and hasattr(context, 'META'):
        auth_header = context.META.get('HTTP_AUTHORIZATION')
        
    if auth_header and auth_header.startswith('Bearer '):
        try:
            token = auth_header.split(' ')[1]
            from rest_framework_simplejwt.authentication import JWTAuthentication
            validated_token = JWTAuthentication().get_validated_token(token)
            user = JWTAuthentication().get_user(validated_token)
            return user
        except Exception:
            pass
    return None

class UserType(DjangoObjectType):
    avatar = graphene.String()

    class Meta:
        model = User
        fields = ("id", "username", "role")

    def resolve_avatar(self, info):
        if hasattr(self, 'profile') and self.profile.avatar:
            request = info.context
            if request:
                return request.build_absolute_uri(self.profile.avatar.url)
            return self.profile.avatar.url
        from users.serializers import get_default_avatar_url
        return get_default_avatar_url(self.username)

class SectionType(DjangoObjectType):
    class Meta:
        model = Section
        fields = ("id", "name", "description")

class LevelType(DjangoObjectType):
    class Meta:
        model = Level
        fields = ("id", "name", "section", "order")

class SubjectType(DjangoObjectType):
    class Meta:
        model = Subject
        fields = ("id", "name", "level", "description", "order")

class NoteType(DjangoObjectType):
    class Meta:
        model = Note
        fields = ("id", "header", "content", "created_at")

class RoleModelType(DjangoObjectType):
    class Meta:
        model = RoleModel
        fields = ("id", "name", "contribution", "image")

class PracticalProjectType(DjangoObjectType):
    steps = graphene.List(graphene.String)  # a real list; left alone it arrives as one long text

    class Meta:
        model = PracticalProject
        fields = ("id", "title", "description", "steps", "guide_url")

    def resolve_steps(self, info):
        steps = self.steps or []
        return steps.splitlines() if isinstance(steps, str) else [str(step) for step in steps]

class DiscussionMessageType(DjangoObjectType):
    class Meta:
        model = DiscussionMessage
        fields = ("id", "user", "comment", "time")

def check_club_subscribed(club, info):
    return is_member(club, get_authenticated_user(info.context))

def club_membership(club, info):
    from .serializers import membership_info
    return membership_info(club, user=get_authenticated_user(info.context))


class ClubType(DjangoObjectType):
    curriculum = GenericScalar()
    role_models = graphene.List(RoleModelType)
    discussion = graphene.List(DiscussionMessageType)
    notes = graphene.List(NoteType)
    practical = graphene.Field(PracticalProjectType)
    is_subscribed = graphene.Boolean()
    price = graphene.Float()
    subscription_duration_days = graphene.Int()
    membership_expires_at = graphene.DateTime()
    can_renew = graphene.Boolean()

    class Meta:
        model = Club
        fields = ("id", "name", "icon", "description", "level", "subject", "type", "popular", "notes", "practical", "price", "subscription_duration_days", "is_subscribed")

    def resolve_is_subscribed(self, info):
        return check_club_subscribed(self, info)

    def resolve_membership_expires_at(self, info):
        membership = club_membership(self, info)
        return membership['expires_at'] if membership else None

    def resolve_can_renew(self, info):
        membership = club_membership(self, info)
        return bool(membership and membership['can_renew'])

    def resolve_price(self, info):
        return self.price

    def resolve_subscription_duration_days(self, info):
        return self.subscription_duration_days

    # What members pay for. Anyone else gets the topic titles and nothing more.
    def resolve_curriculum(self, info):
        return curriculum(self, get_authenticated_user(info.context))

    def resolve_role_models(self, info):
        return self.role_models.all() if check_club_subscribed(self, info) else []

    def resolve_discussion(self, info):
        if not check_club_subscribed(self, info):
            return []
        return self.discussion.select_related('user__profile').order_by("-time")

    def resolve_notes(self, info):
        return self.notes.all() if check_club_subscribed(self, info) else []

    def resolve_practical(self, info):
        return getattr(self, 'practical', None) if check_club_subscribed(self, info) else None


class Query(graphene.ObjectType):
    all_clubs = graphene.List(
        ClubType,
        subcategory_id=graphene.Int(),
        type=graphene.String()
    )
    club_detail = graphene.Field(
        ClubType,
        id=graphene.ID(required=True),
        type=graphene.String()
    )

    def resolve_all_clubs(self, info, subcategory_id=None, type=None):
        queryset = Club.objects.select_related('level').all()
        if subcategory_id:
            queryset = queryset.filter(level_id=subcategory_id)
        if type:
            queryset = queryset.filter(type=type)
        return queryset

    def resolve_club_detail(self, info, id, type=None):
        try:
            club = Club.objects.select_related('level', 'subject').get(pk=id)
        except Club.DoesNotExist:
            return None
        return club

class PostDiscussionMessage(graphene.Mutation):
    class Arguments:
        club_id = graphene.ID(required=True)
        comment = graphene.String(required=True)

    success = graphene.Boolean()
    message = graphene.Field(DiscussionMessageType)

    def mutate(self, info, club_id, comment):
        user = get_authenticated_user(info.context)
        if not user or user.is_anonymous:
            raise Exception("Please sign in to join the discussion.")

        try:
            club = Club.objects.get(pk=club_id)
        except Club.DoesNotExist:
            raise Exception("Club not found")

        if not is_member(club, user):
            raise Exception("You must pay and join this club to participate in the discussions.")

        msg = DiscussionMessage.objects.create(
            club=club,
            user=user,
            comment=comment
        )

        return PostDiscussionMessage(success=True, message=msg)

class Mutation(graphene.ObjectType):
    post_discussion_message = PostDiscussionMessage.Field()
