"""Who may open what in a club. Both APIs (REST and GraphQL) ask here, so they always agree."""
from django.db.models import Q
from django.utils import timezone

from .club_models import Club, ClubSubscription


def current_memberships(user):
    """The user's paid memberships that have not ended."""
    if not user or user.is_anonymous:
        return ClubSubscription.objects.none()
    return ClubSubscription.objects.filter(user=user, status='active').filter(
        Q(expires_at__gt=timezone.now()) | Q(expires_at__isnull=True))


def is_member(club, user):
    if not user or user.is_anonymous:
        return False
    return user.is_superuser or current_memberships(user).filter(club=club).exists()


def member_clubs(user):
    return Club.objects.filter(pk__in=current_memberships(user).values('club'))


def club_subject(club):
    """The subject a club teaches: its own, or the closest one in its level."""
    return (club.subject or club.level.subjects.filter(name__icontains=club.name).first()
            or club.level.subjects.first())


def open_subjects(user):
    """Ids of the subjects whose lessons this user may read, or None for all of them."""
    if user and user.is_staff:
        return None
    clubs = member_clubs(user).select_related('subject', 'level')
    return {subject.pk for subject in map(club_subject, clubs) if subject}


def only_open(queryset, user, path):
    """Keep the rows of `queryset` whose subject, found along `path`, is open to this user."""
    subjects = open_subjects(user)
    return queryset if subjects is None else queryset.filter(**{f'{path}__in': subjects})
