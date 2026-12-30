"""Payment receipt as a PDF (used for email attachments and the download endpoint)."""
from io import BytesIO

from pathlib import Path

from notifications.brand import brand
from notifications.format import fmt_date, to_display_tz
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

# The platform's colours (same as the emails).
TEAL = colors.HexColor('#1c9795')
TEAL_DARK = colors.HexColor('#157f7d')
YELLOW = colors.HexColor('#ffdf4e')
INK = colors.HexColor('#22272a')
BODY = colors.HexColor('#475057')
MUTED = colors.HexColor('#6b7479')
LINE = colors.HexColor('#dbe7e7')
PANEL = colors.HexColor('#f5f9f9')
GOOD = colors.HexColor('#1f7a55')
GOOD_BG = colors.HexColor('#eaf7f1')
MARK = Path(__file__).resolve().parent.parent / 'notifications' / 'assets' / 'edumerc-mark.png'

TYPE_LABELS = {
    'SHOP': 'Shop order',
    'CLUB': 'Club membership',
    'QUEST': 'EduQuest order',
    'COACH': 'Coaching session',
    'TOPUP': 'Wallet top-up',
    'ORDER': 'Payment',
}


def money(amount, currency='UGX'):
    return f'{currency} {int(round(amount)):,}'


def receipt_filename(txn):
    return f'EduMerc-receipt-{txn.merchant_reference}.pdf'


def receipt_lines(txn):
    """(description, quantity, unit price, line total) rows for what was paid."""
    rows = []
    shop_orders = list(txn.shop_orders.prefetch_related('items__product')) or \
        list(txn.orders.prefetch_related('items__product'))
    for order in shop_orders:
        for item in order.items.all():
            rows.append((f'{item.display_title}', item.quantity, item.price, item.price * item.quantity))
        if order.delivery_fee:
            place = f' – {order.delivery_place}' if order.delivery_place else ''
            rows.append((f'{order.get_delivery_method_display()}{place}', 1, order.delivery_fee, order.delivery_fee))
        if order.discount_total:
            rows.append((f'Discount ({order.coupon_code})' if order.coupon_code else 'Discount', 1,
                         -order.discount_total, -order.discount_total))
        # The part of the order paid from the wallet outside this payment.
        other_wallet = order.wallet_applied - (txn.amount if txn.payment_method == 'WALLET' else 0)
        if other_wallet > 0:
            rows.append(('Paid from your EduMerc wallet', 1, -other_wallet, -other_wallet))
    for sub in txn.club_subscriptions.select_related('club'):
        days = sub.club.subscription_duration_days
        period = f'{days} days' if days else 'lifetime access'
        rows.append((f'{sub.club.name} club membership ({period})', 1, txn.amount, txn.amount))
    for m_order in txn.material_orders.all():
        rows.append((f'EduQuest order {m_order.reference} – {m_order.total_sets} sets', 1, txn.amount, txn.amount))
    for session in txn.coaching_sessions.select_related('coach__user'):
        coach = session.coach.user.get_full_name() or session.coach.user.username
        rows.append((f'Coaching session {session.booking_id} with {coach} ({session.duration} h, {session.date})',
                     1, txn.amount, txn.amount))
    if not rows:
        rows.append((txn.description, 1, txn.amount, txn.amount))
    return rows


def order_code(txn):
    order = txn.shop_orders.first() or txn.orders.first()
    return order.code if order is not None else ''


def render_receipt_pdf(txn):
    letterhead = brand()
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm,
                            title=f'Receipt {txn.merchant_reference}', author=letterhead['legal_name'])
    width = doc.width - 12  # the frame keeps 6pt padding on each side
    styles = getSampleStyleSheet()
    base = styles['Normal']
    wordmark = ParagraphStyle('wordmark', parent=base, fontName='Helvetica-Bold', fontSize=22, leading=24)
    label = ParagraphStyle('label', parent=base, fontName='Helvetica-Bold', fontSize=7.5, leading=10,
                           textColor=MUTED, spaceAfter=2)
    label_right = ParagraphStyle('label_right', parent=label, alignment=TA_RIGHT, textColor=TEAL_DARK, fontSize=9)
    small = ParagraphStyle('small', parent=base, fontSize=8.5, textColor=MUTED, leading=12)
    small_right = ParagraphStyle('small_right', parent=small, alignment=TA_RIGHT, textColor=BODY, fontSize=9)
    normal = ParagraphStyle('normal', parent=base, fontSize=9.5, textColor=INK, leading=13.5)
    cell = ParagraphStyle('cell', parent=normal, textColor=BODY)

    user = txn.user
    paid_on = to_display_tz(txn.settled_at or txn.updated_at)
    method = 'EduMerc wallet' if txn.payment_method == 'WALLET' else (txn.payment_method or 'PesaPal')
    code = order_code(txn)

    logo = Table([[Image(str(MARK), width=13 * mm, height=13 * mm),
                   Paragraph('<font color="#1c9795">Edu</font><font color="#2f3437">merc</font>', wordmark)]],
                 colWidths=[16 * mm, 60 * mm])
    logo.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('LEFTPADDING', (0, 0), (-1, -1), 0)]))
    reference = (f'No. {txn.merchant_reference}<br/>' + (f'Order {code}<br/>' if code else '') + fmt_date(paid_on))
    header = Table([[logo, [Paragraph('PAYMENT RECEIPT', label_right), Paragraph(reference, small_right)]]],
                   colWidths=[width * 0.55, width * 0.45])
    header.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('LEFTPADDING', (0, 0), (-1, -1), 0),
                                ('RIGHTPADDING', (0, 0), (-1, -1), 0)]))

    rule = Table([['', '']], colWidths=[22 * mm, width - 22 * mm], rowHeights=[1.3 * mm])
    rule.setStyle(TableStyle([('BACKGROUND', (0, 0), (0, 0), YELLOW), ('BACKGROUND', (1, 0), (1, 0), TEAL)]))

    billed = Table([[
        [Paragraph('BILLED TO', label), Paragraph(f'{user.get_full_name() or user.username}<br/>{user.email}', normal)],
        [Paragraph('PAYMENT', label), Paragraph(f'{TYPE_LABELS.get(txn.transaction_type, "Payment")}<br/>'
                                                f'Paid with {method}', normal)],
        [Paragraph('STATUS', label), Paragraph('<font color="#1f7a55"><b>PAID IN FULL</b></font>', normal)],
    ]], colWidths=[width * 0.42, width * 0.36, width * 0.22])
    billed.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), PANEL), ('BOX', (0, 0), (-1, -1), 0.6, LINE),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('TOPPADDING', (0, 0), (-1, -1), 8), ('BOTTOMPADDING', (0, 0), (-1, -1), 9),
        ('LEFTPADDING', (0, 0), (-1, -1), 10),
    ]))

    data = [['DESCRIPTION', 'QTY', 'UNIT PRICE', 'AMOUNT']]
    for desc, qty, unit, total in receipt_lines(txn):
        data.append([Paragraph(desc, cell), str(qty), money(unit, txn.currency), money(total, txn.currency)])
    data.append(['', '', 'Total paid', money(txn.amount, txn.currency)])
    items = Table(data, colWidths=[width - 82 * mm, 14 * mm, 34 * mm, 34 * mm], repeatRows=1)
    items.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'), ('FONTSIZE', (0, 0), (-1, 0), 7.5),
        ('TEXTCOLOR', (0, 0), (-1, 0), MUTED), ('LINEBELOW', (0, 0), (-1, 0), 0.8, LINE),
        ('FONTSIZE', (0, 1), (-1, -1), 9.5), ('TEXTCOLOR', (1, 1), (-1, -2), BODY),
        ('ALIGN', (1, 0), (-1, -1), 'RIGHT'), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LINEBELOW', (0, 1), (-1, -2), 0.5, LINE),
        ('FONTNAME', (2, -1), (-1, -1), 'Helvetica-Bold'), ('FONTSIZE', (2, -1), (-1, -1), 11),
        ('TEXTCOLOR', (2, -1), (2, -1), INK), ('TEXTCOLOR', (3, -1), (3, -1), GOOD),
        ('BACKGROUND', (2, -1), (-1, -1), GOOD_BG),
        ('TOPPADDING', (0, 0), (-1, -1), 7), ('BOTTOMPADDING', (0, 0), (-1, -1), 7),
        ('LEFTPADDING', (0, 0), (0, -1), 0),
    ]))

    contacts = ' · '.join(link['text'] for link in letterhead['contact_links'])
    story = [
        header, Spacer(1, 5 * mm), rule, Spacer(1, 8 * mm), billed, Spacer(1, 8 * mm), items, Spacer(1, 12 * mm),
        Paragraph('Thank you for learning with EduMerc.', ParagraphStyle('thanks', parent=normal,
                                                                         fontName='Helvetica-Bold')),
        Spacer(1, 1.5 * mm),
        Paragraph('Keep this receipt as your proof of payment. Questions about it? Contact us and quote the '
                  'receipt number.', small),
        Spacer(1, 6 * mm),
        Paragraph(contacts, small),
        Paragraph(letterhead['legal_line'], small),
    ]
    doc.build(story)
    return buffer.getvalue()
