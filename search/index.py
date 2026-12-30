"""Keeps SearchEntry in step with the records it describes."""
import hashlib
import logging

from django.db import DatabaseError, connection, transaction

from core.jobs import tracked

from . import meaning
from .glossary import split
from .models import SearchEntry
from .sources import SOURCES, text

logger = logging.getLogger(__name__)
TABLE = SearchEntry._meta.db_table
_has_vectors = False


def has_vectors():
    """Whether the embedding column is there. Looked up until it is, then remembered."""
    global _has_vectors
    if not _has_vectors:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
                           "AND table_name = %s AND column_name = 'embedding'", [TABLE])
            _has_vectors = cursor.fetchone() is not None
    return _has_vectors


def set_up_vectors(connection=connection):
    """Add the embedding column if this Postgres offers pgvector. Safe to repeat, and never fails a deploy."""
    try:
        with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
            cursor.execute('CREATE EXTENSION IF NOT EXISTS vector')
            cursor.execute(f'ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS embedding vector({meaning.SIZE})')
        return True
    except DatabaseError as error:
        logger.warning('Search by meaning needs the pgvector extension; matching words only for now. %s', error)
        return False


def version(entry_meaning):
    return hashlib.sha256(f'{meaning.NAME}|{entry_meaning}'.encode()).hexdigest()


def _write(kind, object_id, entries):
    saved = {entry.part: entry for entry in SearchEntry.objects.filter(kind=kind, object_id=object_id)}
    for entry in entries:
        fields = {
            'module': entry.module, 'title': entry.title[:255], 'detail': entry.detail[:255], 'link': entry.link,
            'title_words': ' '.join(split(entry.title)),
            'words': ' '.join(split(f'{entry.title} {entry.detail} {entry.about} {entry.also}')),
            'meaning': entry.about if entry.part else text(entry.title, entry.about),
        }
        old = saved.pop(entry.part, None)
        if old is None or any(getattr(old, name) != value for name, value in fields.items()):
            SearchEntry.objects.update_or_create(kind=kind, object_id=object_id, part=entry.part, defaults=fields)
    if saved:
        SearchEntry.objects.filter(pk__in=[entry.pk for entry in saved.values()]).delete()


def sync(kind, object_id):
    """Bring one record's entries up to date, or remove them when customers may no longer see it."""
    records, describe = SOURCES[kind]
    item = records().filter(pk=object_id).first()
    _write(kind, object_id, describe(item) if item else [])


def sync_all():
    for kind, (records, describe) in SOURCES.items():
        seen = []
        for item in records():
            seen.append(item.pk)
            _write(kind, item.pk, describe(item))
        SearchEntry.objects.filter(kind=kind).exclude(object_id__in=seen).delete()
    return SearchEntry.objects.count()


def fill_vectors():
    """Read every entry that is new or changed. Returns how many were read."""
    if not has_vectors():
        return 0
    waiting = [(pk, words, version(words)) for pk, words, embedded
               in SearchEntry.objects.values_list('pk', 'meaning', 'embedded') if embedded != version(words)]
    if not waiting or not meaning.ready(wait=True):
        return 0
    for i in range(0, len(waiting), 64):
        batch = waiting[i:i + 64]
        vectors = meaning.embed([words for _, words, _ in batch])
        with connection.cursor() as cursor:
            cursor.executemany(f'UPDATE {TABLE} SET embedding = %s::vector, embedded = %s WHERE id = %s',
                               [(str(vector), made_from, pk) for (pk, _, made_from), vector in zip(batch, vectors)])
    return len(waiting)


@tracked('search_read_changes')
def read_changes():
    return f'{fill_vectors()} read'


@tracked('search_rebuild')
def rebuild():
    """Everything again, for changes that no signal announces, such as bulk updates."""
    return f'{sync_all()} entries, {fill_vectors()} read'
