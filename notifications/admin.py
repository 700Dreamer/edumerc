from django.contrib import admin, messages
from django.utils import timezone
from django.utils.html import format_html

from .mailer import deliver
from .models import AdminNotification, EmailLog


@admin.register(EmailLog)
class EmailLogAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'event_key', 'to', 'subject', 'status', 'attempts', 'reason')
    list_filter = ('status', 'audience', 'event_key', 'created_at')
    search_fields = ('to', 'subject', 'event_key', 'dedupe_key', 'subject_id')
    date_hierarchy = 'created_at'
    readonly_fields = (
        'event_key', 'audience', 'to', 'user', 'subject', 'status', 'reason', 'attempts', 'dedupe_key',
        'subject_type', 'subject_id', 'attachments', 'meta', 'created_at', 'updated_at', 'sent_at', 'preview',
    )
    exclude = ('body_html', 'body_text')
    actions = ['resend']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description='Preview')
    def preview(self, obj):
        if not obj.body_html:
            return '—'
        return format_html(
            '<iframe srcdoc="{}" style="width:100%;max-width:640px;height:720px;border:1px solid #ddd;'
            'border-radius:8px;background:#fff;" sandbox></iframe>', obj.body_html,
        )

    @admin.action(description='Send selected emails again')
    def resend(self, request, queryset):
        sent = failed = 0
        for log in queryset.exclude(body_html=''):
            copy = EmailLog.objects.create(
                event_key=log.event_key, audience=log.audience, to=log.to, user=log.user, subject=log.subject,
                body_html=log.body_html, body_text=log.body_text, attachments=log.attachments,
                subject_type=log.subject_type, subject_id=log.subject_id,
                meta={**(log.meta or {}), 'resent_from': log.pk, 'resent_by': request.user.username},
            )
            if deliver(copy.pk) == EmailLog.STATUS_SENT:
                sent += 1
            else:
                failed += 1
        self.message_user(request, f'{sent} sent, {failed} failed.', messages.WARNING if failed else messages.SUCCESS)


@admin.register(AdminNotification)
class AdminNotificationAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'unread', 'title', 'kind', 'open_link')
    list_filter = ('kind', ('read_at', admin.EmptyFieldListFilter))
    search_fields = ('title', 'body')
    readonly_fields = ('kind', 'title', 'body', 'link', 'created_at', 'read_at', 'read_by')
    actions = ['mark_read']

    def has_add_permission(self, request):
        return False

    @admin.display(boolean=True, description='Unread')
    def unread(self, obj):
        return obj.read_at is None

    @admin.display(description='Link')
    def open_link(self, obj):
        return format_html('<a href="{}">Open</a>', obj.link) if obj.link else '—'

    @admin.action(description='Mark as read')
    def mark_read(self, request, queryset):
        updated = queryset.filter(read_at__isnull=True).update(read_at=timezone.now(), read_by=request.user)
        self.message_user(request, f'{updated} marked as read.')

    def changelist_view(self, request, extra_context=None):
        unread = AdminNotification.objects.filter(read_at__isnull=True).count()
        extra_context = {**(extra_context or {}), 'title': f'Notifications ({unread} unread)'}
        return super().changelist_view(request, extra_context=extra_context)
