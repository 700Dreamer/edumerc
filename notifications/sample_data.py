"""Realistic sample content for each email event, for previews and test sends."""
from django.conf import settings

F = getattr(settings, 'FRONTEND_URL', '')
B = getattr(settings, 'BACKEND_URL', '')

_payment = {
    'name': 'Sarah',
    'customer_name': 'Sarah Namubiru',
    'customer_email': 'sarah@example.com',
    'reference': 'EC-CLUB-7F3A21C9',
    'amount': 'UGX 5,000',
    'type_label': 'Club membership',
    'description': 'Subscription for Club: P.5 Science Club',
    'eyebrow': 'Welcome',
    'headline': 'Welcome to P.5 Science Club',
    'subject_line': 'Welcome to P.5 Science Club: your membership is active',
    'intro': ('Your membership is active until 5 Mar 2027. Lessons, notes, practical projects and the '
              'discussion board are all open to you now.'),
    'details': [
        {'label': 'For', 'value': 'Subscription for Club: P.5 Science Club'},
        {'label': 'Access until', 'value': '5 Mar 2027'},
        {'label': 'Amount', 'value': 'UGX 5,000'},
        {'label': 'Paid with', 'value': 'MTN UG'},
        {'label': 'Date', 'value': '5 Dec 2026, 10:42'},
        {'label': 'Reference', 'value': 'EC-CLUB-7F3A21C9'},
    ],
    'button': {'text': 'Open the club', 'url': f'{F}/club/1'},
    'retry_button': {'text': 'Try again', 'url': f'{F}/club/1'},
    'admin_button': {'text': 'Open in admin', 'url': f'{B}/admin/payments/transaction/'},
}

_booking = {
    'name': 'Sarah',
    'booking_id': 'BK-4C9E1A',
    'coach_name': 'Mr. Okello David',
    'student_name': 'Sarah Namubiru',
    'note': 'I would like to revise fractions before the exams.',
    'details': [
        {'label': 'Booking ID', 'value': 'BK-4C9E1A'},
        {'label': 'Coach', 'value': 'Mr. Okello David'},
        {'label': 'Date', 'value': '12 Dec 2026'},
        {'label': 'Time', 'value': '10:00 – 11:00'},
        {'label': 'Duration', 'value': '1 hour'},
        {'label': 'Price', 'value': 'UGX 30,000'},
    ],
    'button': {'text': 'Pay for my session', 'url': f'{F}/profile?tab=bookings'},
}

_quest = {
    'name': 'Sarah',
    'reference': 'EQ-2026-0042',
    'school_name': 'Kampala Parents School',
    'amount': 'UGX 1,250,000',
    'details': [
        {'label': 'Order ref', 'value': 'EQ-2026-0042'},
        {'label': 'School', 'value': 'Kampala Parents School'},
        {'label': 'Total sets', 'value': '250'},
        {'label': 'Amount', 'value': 'UGX 1,250,000'},
        {'label': 'Term', 'value': 'End of Term'},
    ],
    'button': {'text': 'View my EduQuest orders', 'url': f'{F}/profile?tab=quest'},
    'pay_button': {'text': 'Pay for this order', 'url': f'{F}/profile?tab=quest'},
    'admin_button': {'text': 'Review in admin', 'url': f'{B}/admin/eduquest/materialorder/'},
    'steps_received': [
        {'label': 'Request received', 'done': True},
        {'label': 'Approval', 'current': True},
        {'label': 'Payment'},
        {'label': 'Delivery'},
    ],
}

_items = [
    {'image': '', 'name': 'Mathematics Pupil Book P5', 'meta': '', 'qty': 1, 'unit': 'UGX 23,000',
     'total': 'UGX 23,000'},
    {'image': '', 'name': 'White school shirt', 'meta': 'Size 10', 'qty': 2, 'unit': 'UGX 18,000',
     'total': 'UGX 36,000'},
    {'image': '', 'name': 'Blue pens (pack of 10)', 'meta': '', 'qty': 1, 'unit': 'UGX 8,000', 'total': 'UGX 8,000'},
]
_money_paid = [
    {'label': 'Items', 'value': 'UGX 67,000'},
    {'label': 'Delivery', 'value': 'UGX 5,000'},
    {'rule': True},
    {'total': True, 'label': 'Total paid', 'value': 'UGX 72,000', 'tone': 'good'},
]
_delivery = [
    {'label': 'Method', 'value': 'Home or office delivery', 'strong': True},
    {'label': 'Area', 'value': 'Kampala Central'},
    {'label': 'Address', 'value': 'Plot 14, Kira Road', 'sub': 'Opposite Mulago roundabout'},
    {'label': 'Recipient', 'value': 'Sarah Namubiru · 0772 123 456'},
    {'label': 'Expected', 'value': '1–2 working days'},
]
_steps = [
    {'title': 'Paid', 'state': 'done'},
    {'title': 'Being prepared', 'state': 'now', 'note': 'We check and pack every item.'},
    {'title': 'On the way', 'state': 'next', 'note': 'Our rider calls before arriving.'},
    {'title': 'Delivered', 'state': 'next'},
]
_order = {
    'name': 'Sarah',
    'code': 'ES-2612-K7Q2M',
    'order_url': f'{F}/edushop/orders/ES-2612-K7Q2M',
    'items': _items,
    'money_rows': _money_paid,
    'delivery_rows': _delivery,
    'delivery_sentence': 'for delivery to Kampala Central',
    'eta': '1–2 working days',
    'total': 'UGX 72,000',
    'method': 'DELIVERY',
    'place': 'Kampala Central',
    'recipient_phone': '0772 123 456',
    'has_downloads': False,
    'downloads_only': False,
    'steps': _steps,
    'library_url': f'{F}/profile?tab=library',
    'button': {'text': 'Track your order', 'url': f'{F}/edushop/orders/ES-2612-K7Q2M'},
}
_staff = {
    'admin_button': {'text': 'Open the order', 'url': f'{B}/admin/edushop/order/'},
}

_refund_items = [{'image': '', 'name': 'White school shirt', 'meta': 'Size 10', 'qty': 1, 'unit': 'UGX 18,000',
                  'total': 'UGX 18,000'}]
_refund = {
    'name': 'Sarah', 'code': 'ES-2612-K7Q2M', 'refund_code': 'RF-2612-8QW3D', 'amount': 'UGX 18,000',
    'method_label': 'EduMerc wallet', 'is_wallet': True, 'items': _refund_items,
    'items_title': 'Items in this refund', 'whole_order': False, 'customer_message': '',
    'button': {'text': 'View your order', 'url': f'{F}/edushop/orders/ES-2612-K7Q2M'},
}
_refund_rows = [
    {'label': 'Refund', 'value': 'RF-2612-8QW3D', 'strong': True},
    {'label': 'Order', 'value': 'ES-2612-K7Q2M'},
    {'label': 'Reason', 'value': 'Wrong item or size'},
]
_refund_total = [{'rule': True}, {'total': True, 'label': 'Amount', 'value': 'UGX 18,000', 'tone': 'good'}]

SAMPLES = {
    'customer.refund_requested': {
        **_refund, 'details_rows': _refund_rows + _refund_total,
        'customer_words': 'The shirt is size 12, not size 10 as ordered. It is still in its packet.',
    },
    'customer.refund_approved': {
        **_refund, 'method_label': 'Mobile money', 'is_wallet': False,
        'customer_message': 'Thank you for returning the shirt so quickly.',
        'details_rows': _refund_rows + [{'label': 'Refunded to', 'value': 'Mobile money'},
                                        {'label': 'Sent to', 'value': 'MTN 0772 123 456 (Sarah Namubiru)'}]
        + _refund_total,
    },
    'customer.refund_issued': {
        **_refund, 'wallet_balance': 'UGX 23,000',
        'wallet_button': {'text': 'Open my wallet', 'url': f'{F}/profile?tab=finance'},
        'details_rows': _refund_rows + [{'label': 'Refunded to', 'value': 'EduMerc wallet'}] + _refund_total,
    },
    'customer.refund_declined': {
        **_refund, 'decline_reason': ('Uniforms can only be returned unworn and in their packet. The photos show the '
                                      'shirt has been washed, so we are not able to take it back.'),
    },
    'admin.refund_requested': {
        **_refund, 'customer': 'Sarah Namubiru', 'details_rows': _refund_rows + _refund_total,
        'customer_words': 'The shirt is size 12, not size 10 as ordered. It is still in its packet.',
        'contact_rows': [{'label': 'Customer', 'value': 'Sarah Namubiru', 'strong': True},
                         {'label': 'Phone', 'value': '0772 123 456'},
                         {'label': 'Email', 'value': 'sarah@example.com'},
                         {'label': 'Order status', 'value': 'Delivered'},
                         {'label': 'Paid', 'value': 'UGX 72,000'}],
        'admin_button': {'text': 'Review the refund', 'url': f'{B}/admin/edushop/refund/'},
    },
    'customer.back_in_stock': {
        'name': 'Sarah', 'product': 'Primary school shirt (white)', 'size': 'Size 10', 'stock': 3,
        'stock_lead': 'Only 3 left.', 'items_title': 'Back in stock',
        'items': [{'name': 'Primary school shirt (white)', 'meta': 'Size 10', 'total': 'UGX 18,000'}],
        'button': {'text': 'Buy it now', 'url': f'{F}/edushop/product/primary-school-shirt'},
        'manage_reason': 'You asked us to tell you when this was back.',
        'manage_url': f'{F}/edushop/product/primary-school-shirt', 'manage_text': 'View the product',
    },
    'customer.booklist_reminder': {
        'name': 'Sarah', 'school': 'Kampala Parents School', 'term': 'Term 1 2027', 'term_starts': 'Mon 2 Feb 2027',
        'lists_items': [{'name': 'P.5 requirements', 'meta': 'Primary 5', 'note': 'Term 1 · 2027',
                         'link': f'{F}/school/3?tab=booklists', 'action': 'Open the list', 'total': ''},
                        {'name': 'P.6 requirements', 'meta': 'Primary 6', 'note': 'Term 1 · 2027',
                         'link': f'{F}/school/3?tab=booklists', 'action': 'Open the list', 'total': ''}],
        'steps': [{'title': "Open the list for your child's class", 'state': 'now'},
                  {'title': 'Untick anything you already have, choose sizes', 'state': 'next'},
                  {'title': 'Add to cart and check out, with delivery to school if offered', 'state': 'next'}],
        'button': {'text': "Open Kampala Parents School's booklists", 'url': f'{F}/school/3?tab=booklists'},
        'manage_reason': 'You asked for booklist reminders from Kampala Parents School.',
        'manage_url': f'{F}/school/3?tab=booklists', 'manage_text': 'Stop these reminders',
    },
    'customer.review_request': {
        'name': 'Sarah', 'code': 'ES-7K2P9Q', 'count': 2, 'first_product': 'Primary school shirt (white)',
        'items_title': 'How did we do?',
        'items': [{'name': 'Primary school shirt (white)', 'meta': 'Size 10', 'total': '',
                   'link': f'{F}/edushop/product/primary-school-shirt?review=1', 'action': 'Write a review'},
                  {'name': 'MK Primary Mathematics 5', 'meta': '', 'total': '',
                   'link': f'{F}/edushop/product/mk-primary-mathematics-5?review=1', 'action': 'Write a review'}],
        'button': {'text': 'Review Primary school shirt (white)',
                   'url': f'{F}/edushop/product/primary-school-shirt?review=1#reviews'},
        'unsubscribe_url': f'{F}/unsubscribe?t=sample',
    },
    'customer.cart_reminder': {
        'name': 'Sarah', 'count': 3, 'total': 'UGX 54,000', 'more': 0,
        'items': [{'name': 'Primary school shirt (white)', 'meta': 'Size 10', 'qty': 2, 'unit': 'UGX 18,000',
                   'total': 'UGX 36,000'},
                  {'name': 'MK Primary Mathematics 5', 'meta': '', 'qty': 1, 'unit': 'UGX 18,000',
                   'total': 'UGX 18,000'}],
        'coupon': {'code': 'TERM1', 'description': '10% off stationery'},
        'low_stock': ['Primary school shirt (white)'],
        'low_stock_text': 'Primary school shirt (white) is running low.',
        'button': {'text': 'Go to my cart', 'url': f'{F}/edushop/cart'},
        'unsubscribe_url': f'{F}/unsubscribe?t=sample',
    },
    'customer.review_replied': {
        'name': 'Sarah', 'product': 'Primary school shirt (white)', 'rating': 4, 'stars': '★★★★☆',
        'review_title': 'Good quality, runs a little small',
        'review_body': 'The material is thick and washes well. Order one size up if your child is between sizes.',
        'reply': ('Thank you, Sarah. We have added a note about sizing to the product page, and you can swap a size '
                  'within 7 days of delivery if it does not fit.'),
        'button': {'text': 'See it on the product page', 'url': f'{F}/edushop/product/primary-school-shirt#reviews'},
    },
    'customer.payment_received': _payment,
    'customer.payment_failed': {**_payment, 'description': 'Wallet top-up'},
    'admin.payment_received': _payment,

    'customer.order_confirmed': _order,
    'customer.payment_not_completed': {
        **_order, 'reason': 'reminder', 'amount_due': 'UGX 72,000', 'hold_until': '14:30, Friday 5 December',
        'money_rows': _money_paid[:-1] + [{'total': True, 'label': 'Left to pay', 'value': 'UGX 72,000'}],
        'button': {'text': 'Complete payment', 'url': _order['order_url']},
    },
    'customer.order_cancelled': {**_order, 'who': 'system', 'wallet_returned': 'UGX 20,000',
                                 'button': {'text': 'View order', 'url': _order['order_url']}},
    'customer.order_preparing': {**_order, 'staff_note': ''},
    'customer.order_ready_for_pickup': {
        **_order, 'method': 'PICKUP', 'place': 'EduMerc Wandegeya', 'steps': [],
        'pickup_rows': [
            {'label': 'Pickup point', 'value': 'EduMerc Wandegeya', 'strong': True},
            {'label': 'Address', 'value': 'Wandegeya Market, Level 1, Shop 12'},
            {'label': 'Opening hours', 'value': 'Mon–Sat, 8:00–18:00'},
            {'label': 'Phone', 'value': '0200 599 900'},
        ],
    },
    'customer.order_out_for_delivery': {**_order,
                                        'staff_note': 'Your rider is Musa (0701 234 567). Expect him after 2pm.'},
    'customer.order_delivered': {
        **_order, 'delivered_on': 'Friday 5 December at 15:20',
        'receipt_rows': [{'label': 'Order', 'value': 'ES-2612-K7Q2M', 'strong': True},
                         {'label': 'Receipt', 'value': 'EDM-7F3A21C9'}, {'rule': True}, *_money_paid],
    },
    'admin.new_order': {
        **_staff, 'code': 'ES-2612-K7Q2M', 'customer': 'Sarah Namubiru', 'customer_email': 'sarah@example.com',
        'contact_phone': '0772 123 456', 'total': 'UGX 72,000', 'paid_with': 'MTN UG', 'method_short': 'Delivery',
        'delivery_sentence': 'for delivery to Kampala Central', 'downloads_only': False,
        'items': [{**i, 'highlight': bool(i['meta'])} for i in _items], 'items_title': 'To pack',
        'delivery_rows': _delivery + [{'label': 'Customer note', 'value': 'Please call before coming.',
                                       'strong': True}],
        'money_rows': _money_paid,
    },
    'admin.order_payment_failing': {
        **_staff, 'code': 'ES-2612-K7Q2M', 'customer': 'Sarah Namubiru', 'attempts': 3, 'amount_due': 'UGX 72,000',
        'items': _items,
        'contact_rows': [{'label': 'Customer', 'value': 'Sarah Namubiru', 'strong': True},
                         {'label': 'Phone', 'value': '0772 123 456'}, {'label': 'Email', 'value': 'sarah@example.com'},
                         {'label': 'Amount to pay', 'value': 'UGX 72,000'}],
    },
    'admin.low_stock': {
        'admin_button': {'text': 'Open the low-stock list', 'url': f'{B}/admin/edushop/product/?stock=low'},
        'count': 2, 'limit': 5, 'items_title': 'Running low',
        'items': [{'name': 'White school shirt (Size 10)', 'meta': '2 left', 'highlight': True, 'total': ''},
                  {'name': 'Atlas for Primary Schools', 'meta': 'Sold out', 'highlight': True, 'total': ''}],
    },
    'admin.orders_stuck': {
        'admin_button': {'text': 'Open orders', 'url': f'{B}/admin/edushop/order/'}, 'total': 2,
        'groups': [{'title': 'Paid, not started (over 2 days)', 'rows': [
            {'label': 'ES-2612-K7Q2M · Sarah Namubiru', 'value': '3 days', 'tone': 'alert',
             'sub': 'Home or office delivery · UGX 72,000 · since 2 Dec 2026, 09:14'}]},
            {'title': 'Out for delivery for over 3 days', 'rows': [
                {'label': 'ES-2611-P2X9A · John Mukasa', 'value': '4 days', 'tone': 'alert',
                 'sub': 'Delivery to school · UGX 46,000 · since 1 Dec 2026, 11:02'}]}],
    },
    'admin.morning_digest': {
        'today': 'Saturday 6 December',
        'headline': 'Yesterday brought in 4 shop orders worth UGX 312,000. 3 orders are waiting to be prepared.',
        'tiles': [{'label': 'Shop orders', 'value': '4', 'sub': 'UGX 312,000'},
                  {'label': 'Money received', 'value': 'UGX 418,000', 'sub': '9 payments'},
                  {'label': 'New accounts', 'value': '12', 'sub': 'yesterday'}],
        'todo_rows': [{'label': 'Paid, waiting to be prepared', 'value': '3', 'tone': 'alert', 'strong': True},
                      {'label': 'Being prepared', 'value': '1', 'strong': True},
                      {'label': 'Ready for collection', 'value': '0'},
                      {'label': 'Out for delivery', 'value': '2', 'strong': True},
                      {'label': 'Flagged: needs attention', 'value': '0'},
                      {'label': 'Awaiting payment (items reserved)', 'value': '1', 'strong': True},
                      {'label': 'EduQuest requests to approve', 'value': '1', 'tone': 'alert', 'strong': True}],
        'low_stock': [{'name': 'White school shirt (Size 10)', 'meta': '2 left', 'highlight': True, 'total': ''}],
        'health_rows': [{'label': 'Emails that failed to send (24 h)', 'value': '0', 'tone': 'good'},
                        {'label': 'Payments still pending after an hour', 'value': '0', 'tone': 'good'},
                        {'label': 'Background jobs', 'value': 'All running', 'tone': 'good'}],
        'admin_button': {'text': 'Open the admin', 'url': f'{B}/admin/'},
    },
    'admin.gateway_trouble': {
        'errors': 6, 'errors_text': '6 of 6 payment checks failed.',
        'sample_rows': [{'label': 'Error', 'value': 'GET /api/Transactions/GetTransactionStatus failed: timed out'}],
        'admin_button': {'text': 'Open pending payments', 'url': f'{B}/admin/payments/transaction/'},
    },

    'customer.club_expiring': {
        'name': 'Sarah', 'club_name': 'P.5 Science Club', 'when': 'in 7 days', 'ends_on': '12 Dec 2026',
        'price': 'UGX 5,000', 'renew_label': 'Renew for 90 days',
        'button': {'text': 'Renew membership', 'url': f'{F}/club/1'},
    },
    'customer.club_expired': {
        'name': 'Sarah', 'club_name': 'P.5 Science Club', 'ends_on': '12 Dec 2026', 'price': 'UGX 5,000',
        'renew_label': 'Renew for 90 days', 'button': {'text': 'Renew membership', 'url': f'{F}/club/1'},
    },

    'coach.booking_requested': {**_booking, 'name': 'David',
                                'button': {'text': 'View my appointments', 'url': f'{F}/profile?tab=appointments'}},
    'coach.booking_confirmed': _booking,
    'coach.booking_cancelled': {**_booking, 'button': {'text': 'Find a coach', 'url': f'{F}/educoach'}},
    'coach.session_paid': {**_booking, 'name': 'David',
                           'button': {'text': 'View my appointments', 'url': f'{F}/profile?tab=appointments'}},
    'customer.password_reset': {'name': 'Sarah', 'minutes': 60,
                                'button': {'text': 'Choose a new password', 'url': f'{F}/reset-password?u=NA&t=sample'}},
    'quest.order_received': _quest,
    'quest.order_approved': _quest,
    'quest.order_declined': _quest,
    'quest.order_completed': _quest,
    'admin.quest_order_received': _quest,
}


def sample_context(event_key):
    return dict(SAMPLES[event_key])
