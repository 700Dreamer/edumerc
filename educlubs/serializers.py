from rest_framework import serializers
from .models import Section, Level, Subject, Topic, Subtopic, Lesson, Assessment, Question, Choice

class SectionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Section
        fields = ['id', 'name', 'description']

class LevelSerializer(serializers.ModelSerializer):
    section_name = serializers.ReadOnlyField(source='section.name')

    class Meta:
        model = Level
        fields = ['id', 'name', 'section', 'section_name', 'order']

class SubjectSerializer(serializers.ModelSerializer):
    level_name = serializers.ReadOnlyField(source='level.name')

    class Meta:
        model = Subject
        fields = ['id', 'name', 'level', 'level_name', 'description', 'order']

class TopicSerializer(serializers.ModelSerializer):
    class Meta:
        model = Topic
        fields = ['id', 'title', 'subject', 'description', 'order']

class SubtopicSerializer(serializers.ModelSerializer):
    class Meta:
        model = Subtopic
        fields = ['id', 'title', 'topic', 'description', 'order']

class LessonSerializer(serializers.ModelSerializer):
    class Meta:
        model = Lesson
        fields = [
            'id', 'title', 'subtopic', 'objectives', 'content', 
            'video_url', 'duration_minutes', 'order', 'is_published'
        ]

class ChoiceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Choice
        fields = ['id', 'text', 'is_correct']

    # Quizzes are marked on the server; only staff see the right answers here
    def to_representation(self, instance):
        data = super().to_representation(instance)
        if not getattr(getattr(self.context.get('request'), 'user', None), 'is_staff', False):
            data.pop('is_correct')
        return data

class QuestionSerializer(serializers.ModelSerializer):
    choices = ChoiceSerializer(many=True, read_only=True)

    class Meta:
        model = Question
        fields = ['id', 'text', 'choices', 'order']

class AssessmentSerializer(serializers.ModelSerializer):
    questions = QuestionSerializer(many=True, read_only=True)

    class Meta:
        model = Assessment
        fields = ['id', 'title', 'lesson', 'description', 'order', 'questions']

# Nested Serializers for Breadcrumb/Detail views
class LessonDetailSerializer(serializers.ModelSerializer):
    assessments = AssessmentSerializer(many=True, read_only=True)
    
    class Meta:
        model = Lesson
        fields = [
            'id', 'title', 'subtopic', 'objectives', 'content', 
            'video_url', 'duration_minutes', 'order', 'is_published',
            'assessments'
        ]

class SubtopicDetailSerializer(serializers.ModelSerializer):
    lessons = serializers.SerializerMethodField()

    class Meta:
        model = Subtopic
        fields = ['id', 'title', 'topic', 'description', 'order', 'lessons']

    def get_lessons(self, obj):
        user = getattr(self.context.get('request'), 'user', None)
        lessons = only_open(obj.lessons.all(), user, 'subtopic__topic__subject')
        return LessonSerializer(lessons, many=True, context=self.context).data

class TopicDetailSerializer(serializers.ModelSerializer):
    subtopics = SubtopicSerializer(many=True, read_only=True)

    class Meta:
        model = Topic
        fields = ['id', 'title', 'subject', 'description', 'order', 'subtopics']

class SubjectDetailSerializer(serializers.ModelSerializer):
    topics = TopicSerializer(many=True, read_only=True)

    class Meta:
        model = Subject
        fields = ['id', 'name', 'level', 'description', 'order', 'topics']

# ---------------------------------------------------------------------------
# Club‑related serializers
# ---------------------------------------------------------------------------

from .access import is_member, only_open
from .club_models import Club, Note, RoleModel, PracticalProject, DiscussionMessage


def membership_info(club, request=None, user=None):
    """The signed-in user's membership of this club: when it ends and whether it can be renewed now."""
    user = user or getattr(request, 'user', None)
    if not user or user.is_anonymous:
        return None
    from .jobs import can_renew
    sub = club.subscriptions.filter(user=user, status='active').order_by('-expires_at').first()
    if sub is None:
        return None
    return {'expires_at': sub.expires_at, 'can_renew': can_renew(sub)}


class ClubSerializer(serializers.ModelSerializer):
    level_name = serializers.ReadOnlyField(source='level.name')
    is_subscribed = serializers.SerializerMethodField()
    membership = serializers.SerializerMethodField()
    price = serializers.ReadOnlyField()

    class Meta:
        model = Club
        fields = ['id', 'name', 'icon', 'description', 'level', 'level_name', 'type', 'popular', 'price', 'is_subscribed',
                  'membership', 'subscription_duration_days']

    def get_membership(self, obj):
        return membership_info(obj, self.context.get('request'))

    def get_is_subscribed(self, obj):
        return is_member(obj, getattr(self.context.get('request'), 'user', None))

class NoteSerializer(serializers.ModelSerializer):
    class Meta:
        model = Note
        fields = ['id', 'header', 'content', 'created_at']

class RoleModelSerializer(serializers.ModelSerializer):
    class Meta:
        model = RoleModel
        fields = ['id', 'name', 'contribution', 'image']

class PracticalProjectSerializer(serializers.ModelSerializer):
    class Meta:
        model = PracticalProject
        fields = ['id', 'title', 'description', 'steps', 'guide_url']

class DiscussionMessageSerializer(serializers.ModelSerializer):
    club = serializers.PrimaryKeyRelatedField(queryset=Club.objects.all(), required=False)
    message = serializers.CharField(source='comment', required=False)
    comment = serializers.CharField(required=False)
    user = serializers.SerializerMethodField()

    class Meta:
        model = DiscussionMessage
        fields = ['id', 'club', 'user', 'comment', 'message', 'time']

    def get_user(self, obj):
        if not obj.user:
            return {"username": "Anonymous", "avatar": "", "role": "STUDENT"}
        from users.serializers import get_default_avatar_url
        avatar_url = ""
        if hasattr(obj.user, 'profile') and obj.user.profile.avatar:
            request = self.context.get('request')
            if request:
                avatar_url = request.build_absolute_uri(obj.user.profile.avatar.url)
            else:
                avatar_url = obj.user.profile.avatar.url
        else:
            avatar_url = get_default_avatar_url(obj.user.username)
        return {
            "username": obj.user.username,
            "avatar": avatar_url,
            "role": obj.user.role
        }

    def validate(self, attrs):
        if 'comment' not in attrs and 'message' in attrs:
            attrs['comment'] = attrs['message']
        return attrs

# Nested ClubDetailSerializer – re‑uses the existing curriculum serializers
class ClubDetailSerializer(serializers.ModelSerializer):
    level = LevelSerializer(read_only=True)
    notes = NoteSerializer(many=True, read_only=True)
    roleModels = RoleModelSerializer(many=True, read_only=True, source='role_models')
    practical = PracticalProjectSerializer(read_only=True)
    discussion = DiscussionMessageSerializer(many=True, read_only=True)
    curriculum = serializers.SerializerMethodField()
    is_subscribed = serializers.SerializerMethodField()
    membership = serializers.SerializerMethodField()
    price = serializers.ReadOnlyField()

    class Meta:
        model = Club
        fields = [
            'id', 'name', 'icon', 'description', 'type', 'popular',
            'level', 'notes', 'roleModels', 'practical', 'discussion',
            'curriculum', 'price', 'is_subscribed', 'membership', 'subscription_duration_days'
        ]

    def get_membership(self, obj):
        return membership_info(obj, self.context.get('request'))

    def get_is_subscribed(self, obj):
        return is_member(obj, getattr(self.context.get('request'), 'user', None))


    def get_curriculum(self, obj):
        from .learning import curriculum
        return curriculum(obj, getattr(self.context.get('request'), 'user', None))

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        is_subscribed = ret.get('is_subscribed', False)
        if not is_subscribed:
            ret['notes'] = []
            ret['roleModels'] = []
            ret['practical'] = None
            ret['discussion'] = []
        return ret

