"""Updates search when something it describes is saved or deleted."""
import logging

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models.signals import m2m_changed, post_delete, post_save

from educlubs.club_models import Club, Note
from educlubs.models import Lesson, Subject, Topic
from educoach.models import Coach
from edushop.models import Category, Product

from . import index
from .sources import SOURCES

logger = logging.getLogger(__name__)


def clubs_teaching(subject_id):
    return [('club', pk) for pk in Club.objects.filter(subject=subject_id).values_list('pk', flat=True)]


# Records that are not found themselves but change what is said about others
AFFECTED = {
    Note: lambda note: [('club', note.club_id)],
    Topic: lambda topic: clubs_teaching(topic.subject_id),
    Subject: lambda subject: clubs_teaching(subject.pk),
    Lesson: lambda lesson: clubs_teaching(
        Topic.objects.filter(subtopics=lesson.subtopic_id).values_list('subject_id', flat=True).first()),
    Category: lambda category: [('product', pk) for pk in category.products.values_list('pk', flat=True)],
    get_user_model(): lambda user: [('coach', pk) for pk in Coach.objects.filter(user=user.pk).values_list('pk', flat=True)],
}


def update(find):
    """After the change is saved. A problem here must never get in the way of the change itself."""
    def run():
        try:
            for kind, object_id in find():
                index.sync(kind, object_id)
        except Exception:
            logger.exception('Search could not be updated')
    transaction.on_commit(run)


def connect():
    kinds = {records().model: kind for kind, (records, _) in SOURCES.items()}

    def changed(sender, instance, **kwargs):
        if kwargs.get('raw'):
            return
        if sender in kinds:
            pk = instance.pk  # Django clears it after a delete
            update(lambda: [(kinds[sender], pk)])
        else:
            update(lambda: AFFECTED[sender](instance))

    def product_links_changed(instance, action, reverse, **kwargs):
        if not reverse and action.startswith('post_'):
            update(lambda: [('product', instance.pk)])

    for model in [*kinds, *AFFECTED]:
        post_save.connect(changed, sender=model, weak=False, dispatch_uid=f'search-save-{model.__name__}')
        post_delete.connect(changed, sender=model, weak=False, dispatch_uid=f'search-delete-{model.__name__}')
    for links in (Product.levels.through, Product.subjects.through):
        m2m_changed.connect(product_links_changed, sender=links, weak=False, dispatch_uid=f'search-{links.__name__}')
