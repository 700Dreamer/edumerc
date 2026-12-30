from pathlib import Path

from django.core.management.base import BaseCommand
from django.utils.html import escape

from notifications.events import MAIL_EVENTS
from notifications.mailer import render
from notifications.sample_data import SAMPLES, sample_context


class Command(BaseCommand):
    help = 'Write every email (with sample content) as HTML files plus an index page, to review the designs.'

    def add_arguments(self, parser):
        parser.add_argument('folder')

    def handle(self, *args, folder, **options):
        out = Path(folder)
        out.mkdir(parents=True, exist_ok=True)
        rows = []
        for key, event in MAIL_EVENTS.items():
            if key not in SAMPLES:
                continue
            subject, html, text = render(key, sample_context(key))
            name = key.replace('.', '__')
            (out / f'{name}.html').write_text(html, encoding='utf-8')
            (out / f'{name}.txt').write_text(f'Subject: {subject}\n\n{text}\n', encoding='utf-8')
            rows.append(f'<tr><td><a href="{name}.html">{escape(key)}</a></td><td>{escape(subject)}</td>'
                        f'<td>{escape(event.description)}</td><td><a href="{name}.txt">text</a></td></tr>')
        (out / 'index.html').write_text(
            '<!doctype html><meta charset="utf-8"><title>Email previews</title>'
            '<style>body{font:14px system-ui;margin:24px}td{padding:6px 10px;border-bottom:1px solid #ddd}</style>'
            '<h1>Email previews</h1><table>' + ''.join(rows) + '</table>', encoding='utf-8')
        self.stdout.write(self.style.SUCCESS(f'{len(rows)} emails written to {out}'))
