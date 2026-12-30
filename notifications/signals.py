from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from educoach.models import CoachingSession
from .service import NotificationService


@receiver(pre_save, sender=CoachingSession)
def remember_session_state(sender, instance, **kwargs):
    instance._previous_state = None
    if instance.pk:
        instance._previous_state = (
            CoachingSession.objects.filter(pk=instance.pk).values('status', 'payment_status').first()
        )


@receiver(post_save, sender=CoachingSession)
def session_notification_signal(sender, instance, created, **kwargs):
    """Email on real changes only: a new booking, a status change, or the session being paid."""
    if kwargs.get('raw'):
        return
    if created:
        NotificationService.coach_booking_requested(instance)
        return

    previous = getattr(instance, '_previous_state', None) or {}
    if instance.status != previous.get('status'):
        if instance.status == 'confirmed':
            NotificationService.coach_booking_confirmed(instance)
        elif instance.status == 'cancelled':
            NotificationService.coach_booking_cancelled(instance)
    if instance.payment_status == 'paid' and previous.get('payment_status') != 'paid':
        NotificationService.coach_session_paid(instance)
