"""The platform's letterhead: one place for the name, contacts and logo used in emails and receipts."""
import re
from urllib.parse import urlparse

from django.conf import settings


def brand():
    site_url = getattr(settings, 'FRONTEND_URL', '').rstrip('/')
    phone = getattr(settings, 'SUPPORT_PHONE', '')
    whatsapp = re.sub(r'\D', '', getattr(settings, 'SUPPORT_WHATSAPP', '') or '')
    legal = getattr(settings, 'BRAND_LEGAL_NAME', 'EduMerc Marketplace Limited')
    address = getattr(settings, 'BRAND_ADDRESS', '')
    site_host = urlparse(site_url).netloc or site_url
    email = getattr(settings, 'SUPPORT_EMAIL', '')
    links = []
    if phone:
        links.append({'text': phone, 'url': 'tel:' + re.sub(r'[^\d+]', '', phone)})
    if whatsapp:
        links.append({'text': 'WhatsApp', 'url': f'https://wa.me/{whatsapp}'})
    if email:
        links.append({'text': email, 'url': f'mailto:{email}', 'quiet': True})
    links.append({'text': site_host, 'url': site_url})
    return {
        'name': 'EduMerc',
        'contact_links': links,
        'legal_name': legal,
        'legal_line': f'{legal} · {address}' if address else legal,
        'tagline': 'Everything for learning, in one place.',
        'site_url': site_url,
        'site_host': urlparse(site_url).netloc or site_url,
        'support_email': getattr(settings, 'SUPPORT_EMAIL', ''),
        'support_phone': phone,
        'support_phone_link': re.sub(r'[^\d+]', '', phone),
        'whatsapp_url': f'https://wa.me/{whatsapp}' if whatsapp else '',
        'mark_url': getattr(settings, 'MAIL_LOGO_URL', '') or f'{site_url}/email/edumerc-mark.png',
    }
