import re

from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand

from edushop.models import Product
from edushop.storage import private_storage, product_file_path, uses_signed_urls

RANDOM_PATH = re.compile(r'^product_files/[0-9a-f]{32}/')


class Command(BaseCommand):
    help = ('Move download files uploaded before files were kept private: give each an unguessable path '
            'and, when GCS_PRIVATE_BUCKET_NAME is set, move it into the private bucket. Dry run unless --apply.')

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Actually move the files.')

    def handle(self, *args, apply=False, **options):
        moved = missing = ok = 0
        for product in Product.objects.exclude(file='').exclude(file=None).order_by('pk'):
            name = product.file.name
            in_private = private_storage.exists(name)
            source = private_storage if in_private else default_storage
            if not in_private and not default_storage.exists(name):
                missing += 1
                self.stdout.write(self.style.WARNING(f'#{product.pk} {product.title}: file not found ({name})'))
                continue
            if in_private and RANDOM_PATH.match(name):
                ok += 1
                continue
            new_name = product_file_path(product, name)
            self.stdout.write(f'#{product.pk} {product.title}: {name} -> {new_name}'
                              f'{" (private bucket)" if uses_signed_urls() else ""}')
            if not apply:
                continue
            with source.open(name, 'rb') as handle:
                saved = private_storage.save(new_name, handle)
            Product.objects.filter(pk=product.pk).update(file=saved)
            source.delete(name)
            moved += 1
        verb = 'Moved' if apply else 'Would move'
        self.stdout.write(self.style.SUCCESS(
            f'{verb}: {moved if apply else "see above"}; already private: {ok}; missing: {missing}.'))
