"""
The only place that sends email.

Mailer.send() never raises: every outcome (queued, sent, skipped, failed) is
written to EmailLog. Delivery happens after the surrounding database
transaction commits, through the background worker (or inline with MAIL_SYNC),
so a rolled-back request sends nothing.
"""
import logging
import re
from datetime import timedelta
from html import unescape

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.template import Context, Template
from django.template.loader import render_to_string
from django.utils import timezone

from core.jobs import tracked

from .events import get_event
from .models import AdminNotification, EmailLog

logger = logging.getLogger(__name__)


def base_context():
    from .brand import brand
    return {
        'brand': brand(),
        'frontend_url': getattr(settings, 'FRONTEND_URL', ''),
        'year': timezone.now().year,
    }


def render(event_key, context):
    """(subject, html, text) for one email, exactly as it would be sent."""
    event = get_event(event_key)
    full_context = {**base_context(), 'internal': event.audience == 'admin', **context}
    subject = Template(event.subject).render(Context(full_context, autoescape=False))
    subject = re.sub(r'\s+', ' ', subject).strip()
    html = render_to_string(event.template, full_context)
    return subject, html, html_to_text(html)


def html_to_text(html):
    text = re.sub(r'(?is)<(style|head|script)[^>]*>.*?</\1>', '', html)
    # The hidden inbox preview line has no place in the plain-text version.
    text = re.sub(r'(?is)<div style="display:none[^"]*">.*?</div>', '', text, count=1)
    text = re.sub(r'[\u034f\u200c]', '', text)
    text = re.sub(r'(?i)<br\s*/?>|</(p|div|tr|h[1-6]|li)>', '\n', text)
    text = re.sub(r'(?i)<a [^>]*href="([^"]+)"[^>]*>(.*?)</a>', r'\2 (\1)', text)
    text = re.sub(r'<[^>]+>', '', text)
    text = unescape(text)
    lines = [re.sub(r'[ \t]+', ' ', line).strip() for line in text.splitlines()]
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(lines)).strip()


def admin_recipients():
    emails = [e.strip() for e in (getattr(settings, 'NOTIFY_EMAILS', None) or []) if e.strip()]
    if emails:
        return emails
    return list(
        get_user_model().objects.filter(is_superuser=True, is_active=True)
        .exclude(email='').values_list('email', flat=True)
    )


class Mailer:
    @classmethod
    def send(cls, event_key, to, context, *, user=None, about=None, dedupe_key='', dedupe_hours=None,
             attachments=None, meta=None):
        """
        Queue one email. Returns the EmailLog row, or None if even logging failed.

        dedupe_key: if an email with this key was already queued or sent (within
        dedupe_hours, or ever when None), this one is skipped.
        attachments: list of specs resolved at delivery time, e.g.
        [{'type': 'receipt', 'transaction': '<uuid>'}].
        """
        try:
            event = get_event(event_key)
            to = (to or '').strip()
            log = EmailLog(
                event_key=event_key, audience=event.audience, to=to or '-', user=user,
                dedupe_key=dedupe_key[:191], attachments=attachments or [], meta=meta or {},
            )
            if about is not None and getattr(about, 'pk', None) is not None:
                log.subject_type = ContentType.objects.get_for_model(about)
                log.subject_id = str(about.pk)

            skip = cls._skip_reason(event, to, user, dedupe_key, dedupe_hours)
            if skip:
                log.status, log.reason = EmailLog.STATUS_SKIPPED, skip
                log.save()
                return log

            if event.marketing and user is not None:
                from .consent import one_click_url, unsubscribe_page
                context = {**context, 'unsubscribe_url': unsubscribe_page(user)}
                log.meta = {**log.meta, 'list_unsubscribe': one_click_url(user)}
            subject, log.body_html, log.body_text = render(event_key, context)
            log.subject = subject[:255]
            log.status = EmailLog.STATUS_QUEUED
            log.save()

            transaction.on_commit(lambda: cls._dispatch(log.pk))
            return log
        except Exception as exc:  # never let email break the caller
            logger.exception('Could not queue email %s to %s', event_key, to)
            try:
                return EmailLog.objects.create(
                    event_key=event_key, audience='?', to=(to or '-')[:254], status=EmailLog.STATUS_FAILED,
                    reason=f'queue error: {exc}'[:500], dedupe_key='',
                )
            except Exception:
                return None

    @classmethod
    def send_admin(cls, event_key, context, *, title, body='', link='', about=None, dedupe_key='',
                   dedupe_hours=None, meta=None):
        """Email every staff recipient and add a notification to the admin bell."""
        try:
            AdminNotification.objects.create(kind=event_key, title=title[:255], body=body, link=link[:500])
        except Exception:
            logger.exception('Could not create admin notification %s', event_key)
        logs = []
        recipients = admin_recipients()
        if not recipients:
            logger.warning('No admin recipients for %s; set NOTIFY_EMAILS', event_key)
        for email in recipients:
            logs.append(cls.send(
                event_key, email, context, about=about,
                dedupe_key=f'{dedupe_key}:{email}' if dedupe_key else '',
                dedupe_hours=dedupe_hours, meta=meta,
            ))
        return logs

    @staticmethod
    def _skip_reason(event, to, user, dedupe_key, dedupe_hours):
        if not event.enabled:
            return 'event disabled'
        if not to:
            return 'no recipient address'
        profile = getattr(user, 'profile', None) if user is not None else None
        if profile is not None:
            if profile.email_suppressed_at:
                return 'address suppressed'
            if event.marketing and not profile.marketing_opt_in:
                return 'no marketing consent'
        if dedupe_key:
            earlier = EmailLog.objects.filter(
                dedupe_key=dedupe_key[:191], status__in=[EmailLog.STATUS_QUEUED, EmailLog.STATUS_SENT],
            )
            if dedupe_hours:
                earlier = earlier.filter(created_at__gte=timezone.now() - timedelta(hours=dedupe_hours))
            if earlier.exists():
                return 'duplicate'
        return ''

    @staticmethod
    def _dispatch(log_id):
        if getattr(settings, 'MAIL_SYNC', False):
            deliver(log_id)
            return
        try:
            from django_q.tasks import async_task
            async_task('notifications.mailer.deliver', log_id, task_name=f'mail-{log_id}')
        except Exception:
            logger.exception('Could not enqueue email %s; sending inline', log_id)
            deliver(log_id)


def deliver(log_id):
    """Send one queued (or failed) email. Never raises."""
    try:
        log = EmailLog.objects.get(pk=log_id)
    except EmailLog.DoesNotExist:
        return 'missing'
    if log.status in (EmailLog.STATUS_SENT, EmailLog.STATUS_SKIPPED):
        return log.status

    log.attempts += 1
    try:
        headers = {}
        one_click = (log.meta or {}).get('list_unsubscribe')
        if one_click:
            # Mail apps show their own "Unsubscribe" button for these (RFC 8058 one-click).
            headers = {'List-Unsubscribe': f'<{one_click}>', 'List-Unsubscribe-Post': 'List-Unsubscribe=One-Click'}
        message = EmailMultiAlternatives(
            subject=log.subject, body=log.body_text, from_email=settings.DEFAULT_FROM_EMAIL, to=[log.to],
            headers=headers,
        )
        message.attach_alternative(log.body_html, 'text/html')
        for spec in log.attachments or []:
            filename, content, mimetype = resolve_attachment(spec)
            message.attach(filename, content, mimetype)
        message.send(fail_silently=False)
    except Exception as exc:
        log.status = EmailLog.STATUS_FAILED
        log.reason = str(exc)[:500]
        log.save(update_fields=['status', 'reason', 'attempts', 'updated_at'])
        logger.warning('Email %s to %s failed: %s', log.event_key, log.to, exc)
        return log.status

    log.status = EmailLog.STATUS_SENT
    log.reason = ''
    log.sent_at = timezone.now()
    log.save(update_fields=['status', 'reason', 'attempts', 'sent_at', 'updated_at'])
    return log.status


def resolve_attachment(spec):
    kind = spec.get('type')
    if kind == 'receipt':
        from payments.models import Transaction
        from payments.receipts import receipt_filename, render_receipt_pdf

        txn = Transaction.objects.get(pk=spec['transaction'])
        return receipt_filename(txn), render_receipt_pdf(txn), 'application/pdf'
    raise ValueError(f'Unknown attachment type {kind!r}')


# ---------------------------------------------------------------------------
# Scheduled jobs
# ---------------------------------------------------------------------------
@tracked('mail_retry_failed')
def retry_failed(min_age_minutes=10, limit=100):
    """Retry failed emails a few times (SMTP hiccups, timeouts)."""
    cutoff = timezone.now() - timedelta(minutes=min_age_minutes)
    failed = EmailLog.objects.filter(
        status=EmailLog.STATUS_FAILED, attempts__lt=settings.MAIL_MAX_ATTEMPTS, updated_at__lte=cutoff,
    ).exclude(reason__startswith='queue error').order_by('updated_at')[:limit]
    results = {'retried': 0, 'sent': 0}
    for log in failed:
        results['retried'] += 1
        results['sent'] += int(deliver(log.pk) == EmailLog.STATUS_SENT)
    return results


@tracked('mail_prune_logs')
def prune_logs():
    cutoff = timezone.now() - timedelta(days=settings.MAIL_LOG_RETENTION_DAYS)
    deleted, _ = EmailLog.objects.filter(created_at__lt=cutoff).delete()
    return deleted
