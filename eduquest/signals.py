from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from notifications.service import NotificationService
from .models import MaterialOrder


@receiver(pre_save, sender=MaterialOrder)
def remember_order_status(sender, instance, **kwargs):
    instance._previous_status = None
    if instance.pk:
        instance._previous_status = (
            MaterialOrder.objects.filter(pk=instance.pk).values_list('status', flat=True).first()
        )


@receiver(post_save, sender=MaterialOrder)
def material_order_notification_signal(sender, instance, created, **kwargs):
    """Email on real status changes only. Payment emails are sent by the payments module."""
    if kwargs.get('raw'):
        return
    if created:
        NotificationService.quest_order_received(instance)
        return
    if instance.status == getattr(instance, '_previous_status', None):
        return
    if instance.status == 'APPROVED':
        NotificationService.quest_order_approved(instance)
    elif instance.status == 'DECLINED':
        NotificationService.quest_order_declined(instance)
    elif instance.status == 'COMPLETED':
        NotificationService.quest_order_completed(instance)
