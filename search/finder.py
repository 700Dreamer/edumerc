"""Finds entries by their words and by their meaning together."""
from django.db import connection

from . import index, meaning
from .glossary import choices, in_english

# How close in meaning a result has to be: 1 is the same. Unrelated texts score up to about 0.38.
CLOSE_ENOUGH = 0.39
NEAR_THE_BEST = 0.72  # and no further behind the best result than this
MOST = 60


def find(text):
    """Entries from best to worst, each record once: [{kind, id, module, title, detail, link}]."""
    wanted = choices(text)
    if not wanted:
        return []
    # Every word has to be there, or one that means the same; the start of a word is enough
    query = ' & '.join('(' + ' | '.join(f'{word}:*' for word in words) + ')' for words in wanted)
    vector = None
    if len(''.join(words[0] for words in wanted)) > 3 and index.has_vectors() and meaning.ready():
        vector = str(meaning.embed([in_english(text)])[0])

    close = 'coalesce(1 - (embedding <=> %(vector)s::vector), 0)' if vector else '0'
    with connection.cursor() as cursor:
        cursor.execute(f'''
            WITH scored AS (
                SELECT kind, object_id, module, title, detail, link, {close} AS close,
                       to_tsvector('simple', words) @@ to_tsquery('simple', %(query)s) AS has_words,
                       to_tsvector('simple', title_words) @@ to_tsquery('simple', %(query)s) AS in_title
                FROM {index.TABLE}
            ), best AS (
                SELECT DISTINCT ON (kind, object_id) *,
                       close + CASE WHEN in_title THEN 0.8 WHEN has_words THEN 0.4 ELSE 0 END AS score
                FROM scored
                WHERE has_words OR (close >= %(enough)s AND close >= %(near)s * (SELECT max(close) FROM scored))
                ORDER BY kind, object_id, score DESC
            )
            SELECT kind, object_id, module, title, detail, link FROM best
            ORDER BY score DESC, title, object_id LIMIT {MOST}
        ''', {'query': query, 'vector': vector, 'enough': CLOSE_ENOUGH, 'near': NEAR_THE_BEST})
        names = ('kind', 'id', 'module', 'title', 'detail', 'link')
        return [dict(zip(names, row)) for row in cursor.fetchall()]
