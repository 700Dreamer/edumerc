from rest_framework import permissions, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from core.permissions import IsStaffOrReadOnly
from .models import School, SchoolEvent, SchoolReview
from .serializers import SchoolSerializer, SchoolEventSerializer, SchoolReviewSerializer

class SchoolViewSet(viewsets.ModelViewSet):
    queryset = School.objects.all()
    serializer_class = SchoolSerializer
    permission_classes = [IsStaffOrReadOnly]
    lookup_field = 'slug'
    filterset_fields = ['location']

    @action(detail=True, methods=['get'])
    def events(self, request, slug=None):
        school = self.get_object()
        events = school.events.all()
        serializer = SchoolEventSerializer(events, many=True, context={'request': request})
        return Response(serializer.data)

    # Anyone can read reviews; writing one needs an account
    @action(detail=True, methods=['get', 'post'], permission_classes=[permissions.IsAuthenticatedOrReadOnly])
    def reviews(self, request, slug=None):
        school = self.get_object()
        if request.method == 'POST':
            serializer = SchoolReviewSerializer(data=request.data, context={'request': request})
            if school.reviews.filter(user=request.user).exists():
                return Response({'detail': 'You have already reviewed this school.'}, status=400)
            if serializer.is_valid():
                serializer.save(school=school, user=request.user)
                return Response(serializer.data, status=201)
            return Response(serializer.errors, status=400)
        
        reviews = school.reviews.all()
        serializer = SchoolReviewSerializer(reviews, many=True, context={'request': request})
        return Response(serializer.data)

class SchoolEventViewSet(viewsets.ModelViewSet):
    queryset = SchoolEvent.objects.all()
    serializer_class = SchoolEventSerializer
    permission_classes = [IsStaffOrReadOnly]
