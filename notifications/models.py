from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models


class EmailLog(models.Model):
    """One row per email the platform tried to send, whatever the outcome."""

    STATUS_QUEUED = 'queued'
    STATUS_SENT = 'sent'
    STATUS_SKIPPED = 'skipped'
    STATUS_FAILED = 'failed'
    STATUS_CHOICES = (
        (STATUS_QUEUED, 'Queued'),
        (STATUS_SENT, 'Sent'),
        (STATUS_SKIPPED, 'Skipped'),
        (STATUS_FAILED, 'Failed'),
    )

    event_key = models.CharField(max_length=80, db_index=True)
    audience = models.CharField(max_length=20)
    to = models.EmailField()
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name='email_logs')
    subject = models.CharField(max_length=255, blank=True)
    body_html = models.TextField(blank=True)
    body_text = models.TextField(blank=True)
    attachments = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_QUEUED, db_index=True)
    reason = models.CharField(max_length=500, blank=True)
    dedupe_key = models.CharField(max_length=191, blank=True, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)

    # What the email is about (an order, a payment, a booking...)
    subject_type = models.ForeignKey(ContentType, null=True, blank=True, on_delete=models.SET_NULL)
    subject_id = models.CharField(max_length=64, blank=True)
    about = GenericForeignKey('subject_type', 'subject_id')
    meta = models.JSONField(default=dict, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['status', 'updated_at'])]

    def __str__(self):
        return f'{self.event_key} → {self.to} ({self.status})'


class AdminNotification(models.Model):
    """In-admin notification for staff (the "bell")."""

    kind = models.CharField(max_length=80, db_index=True)
    title = models.CharField(max_length=255)
    body = models.TextField(blank=True)
    link = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)
    read_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name='+')

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.title
