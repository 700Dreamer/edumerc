from django.shortcuts import get_object_or_404
from rest_framework import viewsets, permissions, filters
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from django_filters.rest_framework import DjangoFilterBackend
from . import learning
from .access import club_subject, current_memberships, is_member, member_clubs, only_open
from .models import Section, Level, Subject, Topic, Subtopic, Lesson, Assessment
from .serializers import (
    SectionSerializer, LevelSerializer, SubjectSerializer, 
    TopicSerializer, SubtopicSerializer, LessonSerializer, AssessmentSerializer,
    SubjectDetailSerializer, TopicDetailSerializer, SubtopicDetailSerializer, 
    LessonDetailSerializer
)

class SectionViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Section.objects.all()
    serializer_class = SectionSerializer
    permission_classes = [permissions.AllowAny]

class LevelViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Level.objects.all()
    serializer_class = LevelSerializer
    permission_classes = [permissions.AllowAny]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['section']
    ordering_fields = ['order', 'name']

class SubjectViewSet(viewsets.ModelViewSet):
    queryset = Subject.objects.all()
    serializer_class = SubjectSerializer
    permission_classes = [permissions.DjangoModelPermissionsOrAnonReadOnly]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['level', 'level__section']
    ordering_fields = ['order', 'name']

    def get_serializer_class(self):
        if self.action == 'retrieve':
            return SubjectDetailSerializer
        return super().get_serializer_class()

class TopicViewSet(viewsets.ModelViewSet):
    queryset = Topic.objects.all()
    serializer_class = TopicSerializer
    permission_classes = [permissions.DjangoModelPermissionsOrAnonReadOnly]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['subject']
    ordering_fields = ['order', 'title']

    def get_serializer_class(self):
        if self.action == 'retrieve':
            return TopicDetailSerializer
        return super().get_serializer_class()

class SubtopicViewSet(viewsets.ModelViewSet):
    queryset = Subtopic.objects.all()
    serializer_class = SubtopicSerializer
    permission_classes = [permissions.DjangoModelPermissionsOrAnonReadOnly]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['topic']
    ordering_fields = ['order', 'title']

    def get_serializer_class(self):
        if self.action == 'retrieve':
            return SubtopicDetailSerializer
        return super().get_serializer_class()

class LessonViewSet(viewsets.ModelViewSet):
    queryset = Lesson.objects.all()
    serializer_class = LessonSerializer
    permission_classes = [permissions.DjangoModelPermissionsOrAnonReadOnly]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['subtopic', 'is_published']
    ordering_fields = ['order', 'title']

    # Lessons are for members of a club that teaches the subject
    def get_queryset(self):
        return only_open(super().get_queryset(), self.request.user, 'subtopic__topic__subject')

    def get_serializer_class(self):
        if self.action == 'retrieve':
            return LessonDetailSerializer
        return super().get_serializer_class()

class AssessmentViewSet(viewsets.ModelViewSet):
    queryset = Assessment.objects.all()
    serializer_class = AssessmentSerializer
    permission_classes = [permissions.DjangoModelPermissionsOrAnonReadOnly]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['lesson']
    ordering_fields = ['order', 'title']

    def get_queryset(self):
        return only_open(super().get_queryset(), self.request.user, 'lesson__subtopic__topic__subject')

# ---------------------------------------------------------------------------
# Club endpoints (public, no auth required)
# ---------------------------------------------------------------------------

from .club_models import Club
from .serializers import ClubSerializer, ClubDetailSerializer
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework import status

class ClubPagination(PageNumberPagination):
    page_size = 12
    page_size_query_param = 'page_size'
    max_page_size = 100

class ClubListAPIView(viewsets.ReadOnlyModelViewSet):
    """Paginated list of clubs and retrieve detail. Public – allow any."""
    permission_classes = [permissions.AllowAny]
    pagination_class = ClubPagination
    filter_backends = [filters.SearchFilter]
    search_fields = ['name', 'level__name', 'description']

    def get_queryset(self):
        if self.action == 'retrieve':
            return Club.objects.select_related('level', 'subject', 'practical').prefetch_related(
                'notes', 'role_models', 'discussion__user__profile')

        queryset = Club.objects.select_related('level__section', 'subject').all()
        subcategory_id = self.request.query_params.get('subcategory_id')
        club_type = self.request.query_params.get('type')
        if subcategory_id:
            queryset = queryset.filter(level_id=subcategory_id)
        if club_type:
            queryset = queryset.filter(type=club_type)
        return queryset

    def get_serializer_class(self):
        if self.action == 'retrieve':
            return ClubDetailSerializer
        return ClubSerializer

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance)
        data = serializer.data
        # Optional filtering based on ?type=
        club_type = request.query_params.get('type')
        if club_type and club_type != instance.type:
            # Return empty sections for mismatched type
            for key in ['curriculum', 'notes', 'roleModels', 'practical', 'discussion']:
                data[key] = [] if isinstance(data.get(key), list) else None
        return Response(data, status=status.HTTP_200_OK)

    @action(detail=True, methods=['get', 'post'])
    def preview(self, request, pk=None):
        """
        GET clubs/{id}/preview/: what visitors see before joining, with the first lesson.
        POST {question: id, choice: id}: marks one of the free questions.
        """
        club = self.get_object()
        if request.method == 'GET':
            return Response(learning.preview(club))
        result = learning.try_question(club, request.data.get('question'), request.data.get('choice'))
        if result is None:
            raise ValidationError({'detail': 'Join this club to answer its questions.'})
        return Response(result)

    # ---- Learning, for members (see learning.py) ----

    @action(detail=False, methods=['get'], permission_classes=[permissions.IsAuthenticated])
    def mine(self, request):
        """GET clubs/mine/: the clubs the learner has joined, last used first, with how far they are in each."""
        return Response([{'club': ClubSerializer(club, context={'request': request}).data, **summary}
                         for club, summary in learning.my_clubs(request.user)])

    def members_club(self):
        club = self.get_object()
        if not is_member(club, self.request.user):
            raise PermissionDenied('Join this club to open its lessons.')
        return club

    def members_lesson(self, club, lesson_id):
        lesson = get_object_or_404(learning.club_lessons(club).select_related('subtopic__topic').prefetch_related(
            'assessments__questions__choices', 'pieces'), pk=lesson_id)
        learning.check_open(club, lesson, self.request.user)
        return lesson

    @action(detail=True, methods=['get', 'post'], permission_classes=[permissions.IsAuthenticated])
    def learning(self, request, pk=None):
        """
        GET clubs/{id}/learning/: topics and lessons with how far the learner is, what is next, and where help is needed.
        POST {read: [lesson ids], unread: [lesson ids]} for lessons without a quiz; answers with the same.
        """
        club = self.members_club()
        if request.method == 'POST':
            for name, finished in (('read', True), ('unread', False)):
                ids = request.data.get(name) or []
                if not isinstance(ids, list) or not all(isinstance(item, int) for item in ids):
                    raise ValidationError({name: 'Send a list of lesson ids.'})
                learning.set_read(club, request.user, ids, finished)
        return Response(learning.overview(club, request.user))

    @action(detail=True, methods=['get'], permission_classes=[permissions.IsAuthenticated],
            url_path=r'lessons/(?P<lesson_id>\d+)')
    def lesson(self, request, pk=None, lesson_id=None):
        """GET clubs/{id}/lessons/{lesson}/: the lesson and its questions, without the right answers."""
        club = self.members_club()
        return Response(learning.open_lesson(self.members_lesson(club, lesson_id), request.user, request))

    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAuthenticated],
            url_path=r'lessons/(?P<lesson_id>\d+)/try')
    def try_it(self, request, pk=None, lesson_id=None):
        """POST {piece, choice}: whether the answer to a question inside the lesson is right. Nothing is saved."""
        result = learning.try_piece(self.members_lesson(self.members_club(), lesson_id), request.data.get('piece'),
                                    request.data.get('choice'))
        if result is None:
            raise ValidationError({'detail': 'Choose one of the answers.'})
        return Response(result)

    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAuthenticated],
            url_path=r'lessons/(?P<lesson_id>\d+)/quiz')
    def quiz(self, request, pk=None, lesson_id=None):
        """POST {answers: {question id: choice id}}: marks the quiz, and offers help after repeated failures."""
        club = self.members_club()
        result = learning.answer_quiz(club, self.members_lesson(club, lesson_id), request.user, self.answers())
        if result is None:
            raise ValidationError({'detail': 'This lesson has no quiz yet.'})
        return Response(result)

    @action(detail=True, methods=['get', 'post'], permission_classes=[permissions.IsAuthenticated])
    def practice(self, request, pk=None):
        """
        GET clubs/{id}/practice/?size=10: a mixed test across the club.
        POST {questions: [ids], answers: {question id: choice id}}: marks it and shows which topics to go back to.
        """
        club = self.members_club()
        if request.method == 'GET':
            size = request.query_params.get('size', '')
            size = int(size) if size.isdigit() and int(size) in learning.PRACTICE_SIZES else learning.PRACTICE_SIZES[0]
            return Response({'questions': learning.practice_test(club, request.user, size)})
        ids = request.data.get('questions')
        if not isinstance(ids, list) or not all(isinstance(item, int) for item in ids):
            raise ValidationError({'questions': 'Send the list of question ids that were asked.'})
        result = learning.answer_practice(club, request.user, ids, self.answers())
        if result is None:
            raise ValidationError({'detail': 'These questions are no longer in this club.'})
        return Response(result)

    @action(detail=True, methods=['get'], permission_classes=[permissions.IsAuthenticated],
            url_path=r'topics/(?P<topic_id>\d+)/help')
    def topic_help(self, request, pk=None, topic_id=None):
        """GET clubs/{id}/topics/{topic}/help/: coaches and shop products for a topic."""
        club = self.members_club()
        topic = get_object_or_404(Topic, pk=topic_id, subject=club_subject(club))
        return Response(learning.help_with(club, topic, request.user))

    def answers(self):
        answers = self.request.data.get('answers')
        if not isinstance(answers, dict):
            raise ValidationError({'answers': 'Send {question id: choice id}.'})
        return answers

    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAuthenticated], url_path='join')
    def join(self, request, pk=None):
        club = self.get_object()
        user = request.user
        
        # 1. Check if user already has an active subscription
        active_sub = current_memberships(user).filter(club=club).first()
        
        from .jobs import can_renew
        if active_sub and not can_renew(active_sub):
            return Response({"error": "You are already a member of this club."}, status=status.HTTP_400_BAD_REQUEST)
            
        # 2. One subscription row per user and club: reuse it if it exists
        from payments.services import settle_before_retry, start_payment
        from .club_models import ClubSubscription

        existing_sub = club.subscriptions.filter(user=user).select_related('transaction').first()
        if existing_sub and settle_before_retry(existing_sub.transaction):
            # The earlier payment went through; the subscription is now active.
            return Response({"error": "You are already a member of this club."}, status=status.HTTP_400_BAD_REQUEST)

        def link(txn):
            if existing_sub:
                existing_sub.transaction = txn
                # A member renewing early keeps access while paying; the new period starts when this one ends.
                if existing_sub != active_sub:
                    existing_sub.status = 'pending'
                existing_sub.save(update_fields=['transaction', 'status', 'updated_at'])
            else:
                ClubSubscription.objects.create(user=user, club=club, transaction=txn, status='pending')

        transaction_obj, result = start_payment(
            user=user,
            amount=club.price,
            description=f"Subscription for Club: {club.name}",
            transaction_type='CLUB',
            ref_prefix='EC-CLUB',
            link=link,
        )

        if result:
            return Response({
                "redirect_url": result.redirect_url,
                "merchant_reference": transaction_obj.merchant_reference,
                "order_tracking_id": result.order_tracking_id
            })

        return Response({"error": "Failed to initiate payment with PesaPal"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)



from rest_framework.views import APIView
from .club_models import DiscussionMessage
from .serializers import DiscussionMessageSerializer

class MainCategoriesView(APIView):
    permission_classes = [permissions.AllowAny]
    def get(self, request):
        data = [
            { "id": 1, "name": "Subject Clubs", "description": "Academic mastery." },
            { "id": 2, "name": "Social Clubs", "description": "Hobbies and arts.", "comingSoon": True },
            { "id": 3, "name": "Teacher Clubs", "description": "Collaboration." }
        ]
        return Response(data, status=status.HTTP_200_OK)

class SubCategoriesView(APIView):
    permission_classes = [permissions.AllowAny]
    def get(self, request):
        from .models import Level
        levels = Level.objects.all().order_by('order')
        data = [{'id': level.id, 'name': level.name} for level in levels]
        return Response(data, status=status.HTTP_200_OK)

class AIAssistView(APIView):
    permission_classes = [permissions.AllowAny]
    def post(self, request):
        query = request.data.get('query', '').lower()
        if 'photosynthesis' in query:
            response_text = "Photosynthesis is the process used by plants to convert light energy into chemical energy. In desert plants, this often happens via CAM photosynthesis to conserve water."
        elif 'artery' in query or 'vein' in query:
            response_text = "Arteries carry oxygenated blood away from the heart to the body, whereas veins carry deoxygenated blood back to the heart."
        elif 'equation' in query:
            response_text = "An equation is a mathematical statement asserting the equality of two expressions. To solve, perform the same operation on both sides."
        else:
            response_text = "That is a great question! Based on the curriculum context for this club, you should focus on the core concepts, definitions, and practical examples outlined in the modules."
        return Response({"response": response_text}, status=status.HTTP_200_OK)

class DiscussionMessageViewSet(viewsets.ModelViewSet):
    queryset = DiscussionMessage.objects.select_related('user').all()
    serializer_class = DiscussionMessageSerializer
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ['get', 'post']

    # Members read the discussions of their own clubs
    def get_queryset(self):
        messages = super().get_queryset()
        if self.request.user.is_superuser:
            return messages
        return messages.filter(club__in=member_clubs(self.request.user))

    def perform_create(self, serializer):
        user = self.request.user
        club = serializer.validated_data.get('club')
        if club:
            if not is_member(club, user):
                raise PermissionDenied("You must pay and join this club to participate in the discussions.")

        serializer.save(user=user)

