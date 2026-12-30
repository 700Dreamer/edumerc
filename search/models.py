from django.db import models


class SearchEntry(models.Model):
    """
    One searchable line about something customers may see. Never edited by hand: search.index
    writes these from the real records (see sources.py) and can rebuild them at any time.

    The table also has an `embedding` column, added in SQL because it needs the pgvector
    extension. Without that extension the column is missing and search matches words only.
    """
    kind = models.CharField(max_length=20)
    object_id = models.PositiveBigIntegerField()
    # Empty for the record itself; a club also has one entry for each topic it teaches.
    part = models.CharField(max_length=255, blank=True)

    module = models.CharField(max_length=20)
    title = models.CharField(max_length=255)
    detail = models.CharField(max_length=255, blank=True)
    link = models.CharField(max_length=400)

    title_words = models.TextField(blank=True)
    words = models.TextField(blank=True)
    meaning = models.TextField(blank=True, help_text='What the language model reads.')
    # The version of `meaning` the saved embedding was made from.
    embedded = models.CharField(max_length=64, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['kind', 'object_id', 'part'], name='search_entry_once')]
        verbose_name_plural = 'search entries'

    def __str__(self):
        return f'{self.kind} {self.object_id}: {self.title}'
