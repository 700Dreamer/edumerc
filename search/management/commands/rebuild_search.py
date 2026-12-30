from django.core.management.base import BaseCommand

from search import index


class Command(BaseCommand):
    help = 'Build the search index again from scratch. Safe at any time; it also runs every night.'

    def handle(self, *args, **options):
        by_meaning = index.set_up_vectors()
        self.stdout.write(index.rebuild())
        if not by_meaning:
            self.stdout.write('This database has no pgvector extension, so searches match words only.')
