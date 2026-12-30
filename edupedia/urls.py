from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import SchoolViewSet, SchoolEventViewSet

router = DefaultRouter()
# events first: the school route would read "events" as a school's slug
router.register(r'events', SchoolEventViewSet)
router.register(r'', SchoolViewSet, basename='school')

urlpatterns = [
    path('', include(router.urls)),
]
