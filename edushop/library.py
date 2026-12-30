"""Downloads customers own: granting, revoking and issuing short-lived links."""
import os

from django.conf import settings
from django.core import signing
from django.db.models import F
from django.utils import timezone

from .models import LibraryItem, Product
from .storage import private_storage, uses_signed_urls

TOKEN_SALT = 'edushop.download'


class DownloadError(Exception):
    def __init__(self, message, code, status=400):
        super().__init__(message)
        self.message, self.code, self.status = message, code, status


def grant_for_order(order):
    """Give the customer every download in a paid order (re-opens one revoked earlier)."""
    granted = []
    for item in order.items.filter(kind=Product.KIND_DIGITAL):
        entry, created = LibraryItem.objects.get_or_create(
            user_id=order.user_id, product_id=item.product_id, defaults={'order_item': item})
        if not created and entry.revoked_at:
            entry.revoked_at, entry.revoke_reason, entry.order_item = None, '', item
            entry.save(update_fields=['revoked_at', 'revoke_reason', 'order_item'])
        granted.append(entry)
    return granted


def revoke_for_order(order, reason):
    return LibraryItem.objects.filter(order_item__order=order, revoked_at__isnull=True) \
        .update(revoked_at=timezone.now(), revoke_reason=reason[:255])


def owned_product_ids(user):
    if not user or not user.is_authenticated:
        return set()
    return set(LibraryItem.objects.filter(user=user, revoked_at__isnull=True).values_list('product_id', flat=True))


def filename_for(product):
    return os.path.basename(product.file.name) if product.file else ''


def issue_link(entry, build_absolute_uri):
    """Count the download and return {url, expires_in, filename}."""
    if not entry.is_active:
        raise DownloadError('This download is no longer available on your account.', 'revoked', 403)
    product = entry.product
    if not product.file:
        raise DownloadError("This file isn't ready yet. We've been told and will sort it out shortly.",
                            'file_missing', 409)
    seconds = settings.SHOP_DOWNLOAD_LINK_SECONDS
    filename = filename_for(product)
    if uses_signed_urls():
        url = private_storage.url(product.file.name, parameters={
            'response_disposition': f'attachment; filename="{filename}"'})
    else:
        token = signing.dumps({'e': entry.pk, 'u': entry.user_id}, salt=TOKEN_SALT)
        url = build_absolute_uri(f'/api/v1/shop/files/{token}/')
    LibraryItem.objects.filter(pk=entry.pk).update(download_count=F('download_count') + 1,
                                                   last_downloaded_at=timezone.now())
    return {'url': url, 'expires_in': seconds, 'filename': filename}


def entry_for_token(token):
    try:
        data = signing.loads(token, salt=TOKEN_SALT, max_age=settings.SHOP_DOWNLOAD_LINK_SECONDS)
    except signing.SignatureExpired:
        raise DownloadError('This download link has expired. Start the download again from your library.',
                            'expired', 410)
    except signing.BadSignature:
        raise DownloadError('This download link is not valid.', 'invalid', 404)
    entry = LibraryItem.objects.select_related('product').filter(pk=data.get('e'), user_id=data.get('u')).first()
    if entry is None or not entry.is_active or not entry.product.file:
        raise DownloadError('This download is no longer available.', 'unavailable', 404)
    return entry
