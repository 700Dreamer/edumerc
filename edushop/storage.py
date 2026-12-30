"""
Where downloadable product files live.

With GCS_PRIVATE_BUCKET_NAME set, files go to that bucket (no public access)
and customers get short-lived signed links straight from Google. Without it,
files use the default storage under an unguessable folder, and the API streams
them after checking the customer owns the product. Either way the stored path
is never shown to customers.
"""
import os
import uuid

from django.conf import settings
from django.core.files.storage import default_storage
from django.utils.functional import LazyObject


def product_file_path(instance, filename):
    return f'product_files/{uuid.uuid4().hex}/{os.path.basename(filename)}'


def uses_signed_urls():
    return bool(getattr(settings, 'GCS_PRIVATE_BUCKET_NAME', ''))


class _PrivateStorage(LazyObject):
    def _setup(self):
        if uses_signed_urls():
            from storages.backends.gcloud import GoogleCloudStorage
            self._wrapped = GoogleCloudStorage(
                bucket_name=settings.GCS_PRIVATE_BUCKET_NAME,
                location='',
                default_acl='projectPrivate',
                querystring_auth=True,
                expiration=settings.SHOP_DOWNLOAD_LINK_SECONDS,
            )
        else:
            self._wrapped = default_storage


private_storage = _PrivateStorage()


def get_private_storage():
    return private_storage
