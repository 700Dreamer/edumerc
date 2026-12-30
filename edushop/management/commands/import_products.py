from django.core.management.base import BaseCommand, CommandError

from edushop.catalogue_csv import import_products


class Command(BaseCommand):
    help = 'Import or update products from a CSV file (same format as the admin import).'

    def add_arguments(self, parser):
        parser.add_argument('path')
        parser.add_argument('--dry-run', action='store_true', help='Check the file without saving anything.')

    def handle(self, *args, path, dry_run, **options):
        try:
            with open(path, 'rb') as f:
                result = import_products(f, dry_run=dry_run)
        except OSError as exc:
            raise CommandError(str(exc))
        for row, message in result.errors:
            self.stderr.write(f'Row {row}: {message}')
        style = self.style.SUCCESS if result.ok else self.style.ERROR
        self.stdout.write(style(result.summary()))
        if not result.ok:
            raise CommandError('Import failed.')
