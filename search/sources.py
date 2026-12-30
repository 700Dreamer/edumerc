"""
What can be found, and what is said about it. Only things every customer may see belong here:
the words are matched against searches, and title, detail and link are shown to anyone.
"""
from dataclasses import dataclass
from urllib.parse import quote

from educlubs.club_models import Club, Note
from educlubs.models import Lesson, Topic
from educoach.models import Coach
from edufundme.models import Campaign, Scholarship
from edupedia.models import School
from eduquest.models import Material
from edushop.models import Product


@dataclass
class Entry:
    module: str
    title: str
    link: str
    detail: str = ''
    about: str = ''  # what the language model reads after the title
    part: str = ''
    also: str = ''   # words that find it without being shown


def text(*parts):
    return '. '.join(str(part).strip().rstrip('.') for part in parts if part and str(part).strip())


def start(value, length=300):
    return ' '.join(str(value or '').split())[:length]


def school(item):
    yield Entry('edupedia', item.name, f'/school/{quote(item.slug)}', item.location,
                text('School', item.location, item.motto, start(item.description)))


def club(item):
    level, link = item.level.name, f'/club/{item.pk}?type={item.type}'
    subject = item.subject.name if item.subject else ''
    yield Entry('educlubs', item.name, link, level,
                text('Club', level, subject, start(item.description)))
    # Titles of what the club teaches lead to the club. They are members' content, so the
    # result shows the club and never the title that matched.
    topics = set(Note.objects.filter(club=item).values_list('header', flat=True))
    if item.subject_id:
        topics |= set(Topic.objects.filter(subject=item.subject_id).values_list('title', flat=True))
        topics |= set(Lesson.objects.filter(is_published=True, subtopic__topic__subject=item.subject_id)
                      .values_list('title', flat=True))
    for topic in {t.strip()[:255] for t in topics} - {''}:
        yield Entry('educlubs', item.name, link, level, text(topic, subject, level), part=topic, also=topic)


def product(item):
    levels = ' '.join(f'{level.code} {level.name}' for level in item.levels.all())
    subjects = ', '.join(subject.name for subject in item.subjects.all())
    yield Entry('edushop', item.title, f'/edushop/product/{quote(item.slug)}', f'UGX {item.price:,.0f}',
                text(item.category.name, subjects, item.author, start(item.short_description or item.description)),
                also=f'{levels} {item.sku or ""}')


def material(item):
    session = item.get_session_display() if item.session != 'NONE' else ''
    yield Entry('eduquest', item.title, '/eduquest', item.get_material_type_display(),
                text(item.get_material_type_display(), session, start(item.description)))


def coach(item):
    name = item.user.get_full_name() or item.user.username
    subjects, levels = (', '.join(map(str, value or [])) for value in (item.subjects, item.levels))
    yield Entry('educoach', name, f'/educoach?q={quote(name)}', item.title,
                text('Coach', item.title, f'Teaches {subjects}' if subjects else '', levels, start(item.description)))


def scholarship(item):
    yield Entry('edufundme', item.title, '/edufundme', item.provider,
                text('Scholarship, school fees support', item.provider, start(item.description), start(item.eligibility, 150)))


def campaign(item):
    yield Entry('edufundme', item.title, '/edufundme', item.school.name if item.school else '',
                text('Donate to a school project', start(item.description)))


# kind -> (the records customers may see, how each is described)
SOURCES = {
    'school': (lambda: School.objects.all(), school),
    'club': (lambda: Club.objects.select_related('level', 'subject'), club),
    'product': (lambda: Product.objects.visible().select_related('category').prefetch_related('levels', 'subjects', 'variants'), product),
    'material': (lambda: Material.objects.all(), material),
    'coach': (lambda: Coach.objects.filter(user__is_active=True).select_related('user'), coach),
    'scholarship': (lambda: Scholarship.objects.filter(is_active=True), scholarship),
    'campaign': (lambda: Campaign.objects.filter(is_active=True).select_related('school'), campaign),
}
