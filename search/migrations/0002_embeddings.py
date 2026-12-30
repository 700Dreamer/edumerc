from django.db import migrations


def add_embeddings(apps, schema_editor):
    # Skipped where Postgres has no pgvector; `manage.py rebuild_search` adds it later.
    from search.index import set_up_vectors
    set_up_vectors(schema_editor.connection)


class Migration(migrations.Migration):
    dependencies = [('search', '0001_initial')]
    operations = [migrations.RunPython(add_embeddings, migrations.RunPython.noop)]
