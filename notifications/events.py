"""
Every email the platform sends, by key.

audience: 'user' (the customer, student or coach the email is about) or 'admin' (staff).
marketing: only sent to users who opted in.
"""
from dataclasses import dataclass

from django.conf import settings


@dataclass(frozen=True)
class MailEvent:
    key: str
    template: str
    subject: str  # Django template string, rendered with the email's context
    audience: str = 'user'
    marketing: bool = False
    description: str = ''

    @property
    def enabled(self):
        return self.key not in set(getattr(settings, 'MAIL_DISABLED_EVENTS', []) or [])


_EVENTS = [
    # Accounts
    MailEvent('customer.password_reset', 'mail/customer/password_reset.html',
              'Choose a new EduMerc password', description='Someone asked to reset the password. The link works once, for an hour.'),

    # Payments (clubs, EduQuest, coaching, wallet top-ups; shop orders have their own emails below)
    MailEvent('customer.payment_received', 'mail/customer/payment_received.html',
              '{{ subject_line|default:headline }}', description='A payment completed. Receipt attached.'),
    MailEvent('customer.payment_failed', 'mail/customer/payment_failed.html',
              "Your payment didn't go through ({{ reference }})", description='PesaPal reported the payment as failed.'),
    MailEvent('admin.payment_received', 'mail/admin/payment_received.html',
              '[EduMerc] {{ type_label }} payment: {{ amount }}', audience='admin',
              description='Money received for anything other than a shop order.'),

    # Shop orders
    MailEvent('customer.order_confirmed', 'mail/customer/order_confirmed.html',
              '{% if downloads_only %}Your downloads are ready ({{ code }}){% else %}Order {{ code }} confirmed: thank you!{% endif %}',
              description='Order paid. Items, totals, delivery and next steps; receipt attached.'),
    MailEvent('customer.payment_not_completed', 'mail/customer/payment_not_completed.html',
              '{% if reason == "failed" %}Your payment for order {{ code }} didn\'t go through{% else %}Your order {{ code }} is waiting for payment{% endif %}',
              description='A payment attempt failed, or the order is still unpaid after an hour. Once per order.'),
    MailEvent('customer.order_cancelled', 'mail/customer/order_cancelled.html',
              '{% if who == "system" %}Order {{ code }} has been closed{% else %}Order {{ code }} has been cancelled{% endif %}',
              description='An unpaid order was cancelled (by the customer, staff, or because it was not paid in time).'),
    MailEvent('customer.order_preparing', 'mail/customer/order_preparing.html',
              "We're preparing your order {{ code }}", description='Staff started preparing the order.'),
    MailEvent('customer.order_ready_for_pickup', 'mail/customer/order_ready_for_pickup.html',
              'Order {{ code }} is ready to collect', description='Pickup order is packed and waiting.'),
    MailEvent('customer.order_out_for_delivery', 'mail/customer/order_out_for_delivery.html',
              'Order {{ code }} is on its way', description='Order left with the rider (or for the school).'),
    MailEvent('customer.order_delivered', 'mail/customer/order_delivered.html',
              '{% if method == "PICKUP" %}Order {{ code }} collected{% else %}Order {{ code }} delivered{% endif %}: your receipt',
              description='Order delivered or collected. Receipt attached.'),
    MailEvent('customer.refund_requested', 'mail/customer/refund_requested.html',
              "We've received your refund request ({{ refund_code }})",
              description='The customer asked for a refund; staff will review it.'),
    MailEvent('customer.refund_approved', 'mail/customer/refund_approved.html',
              'Your refund of {{ amount }} is approved',
              description='Refund approved; staff will pay it by mobile money, bank or cash.'),
    MailEvent('customer.refund_issued', 'mail/customer/refund_issued.html',
              '{% if is_wallet %}{{ amount }} is back in your EduMerc wallet{% else %}Your refund of {{ amount }} has been sent{% endif %}',
              description='Refund paid (to the wallet, or by hand with a reference).'),
    MailEvent('customer.refund_declined', 'mail/customer/refund_declined.html',
              'About your refund request for order {{ code }}',
              description='Staff declined the refund request, with the reason.'),

    # Bringing customers back
    MailEvent('customer.back_in_stock', 'mail/customer/back_in_stock.html',
              '{{ product }}{% if size %} ({{ size }}){% endif %} is back in stock',
              description='A product or size the customer asked about is in stock again.'),
    MailEvent('customer.booklist_reminder', 'mail/customer/booklist_reminder.html',
              "{{ term }} starts {{ term_starts }}: {{ school }}'s booklists are ready",
              description='Two weeks before term, to parents who asked for reminders from a school.'),
    MailEvent('customer.review_replied', 'mail/customer/review_replied.html',
              'We replied to your review of {{ product }}',
              description='Staff published a reply under the customer\'s review.'),
    MailEvent('customer.review_request', 'mail/customer/review_request.html',
              '{% if count == 1 %}How are you finding {{ first_product }}?{% else %}How are you finding your order {{ code }}?{% endif %}',
              marketing=True, description='A few days after delivery: asks for reviews. Only with marketing consent.'),
    MailEvent('customer.cart_reminder', 'mail/customer/cart_reminder.html',
              'You left {{ count }} item{{ count|pluralize }} in your cart',
              marketing=True, description='Once, a day after the cart was last changed. Only with marketing consent.'),
    MailEvent('admin.refund_requested', 'mail/admin/refund_requested.html',
              '[EduMerc] Refund request {{ refund_code }} · {{ amount }} · order {{ code }}', audience='admin',
              description='A customer asked for a refund.'),
    MailEvent('admin.new_order', 'mail/admin/new_order.html',
              '[EduMerc] New order {{ code }} · {{ total }} · {{ method_short }}', audience='admin',
              description='A shop order was paid: what to pack and where it goes.'),
    MailEvent('admin.order_payment_failing', 'mail/admin/order_payment_failing.html',
              '[EduMerc] {{ customer }} is struggling to pay order {{ code }}', audience='admin',
              description='Three or more failed payment attempts on one order.'),
    MailEvent('admin.low_stock', 'mail/admin/low_stock.html',
              '[EduMerc] Low stock: {{ count }} item{{ count|pluralize }}', audience='admin',
              description='Items that just reached the low-stock level (SHOP_LOW_STOCK_AT).'),
    MailEvent('admin.orders_stuck', 'mail/admin/orders_stuck.html',
              '[EduMerc] {{ total }} order{{ total|pluralize }} waiting too long', audience='admin',
              description='Daily: paid orders not moving, deliveries taking too long.'),
    MailEvent('admin.morning_digest', 'mail/admin/morning_digest.html',
              '[EduMerc] Morning summary · {{ today }}', audience='admin',
              description="Daily 07:00: yesterday's sales, today's to-do list, stock and system health."),
    MailEvent('admin.gateway_trouble', 'mail/admin/gateway_trouble.html',
              '[EduMerc] PesaPal is not responding', audience='admin',
              description='Payment checks against PesaPal keep failing.'),

    # EduClubs
    MailEvent('customer.club_expiring', 'mail/customer/club_expiring.html',
              'Your {{ club_name }} membership ends {{ when }}', description='7 days and 1 day before a membership ends.'),
    MailEvent('customer.club_expired', 'mail/customer/club_expired.html',
              'Your {{ club_name }} membership has ended', description='The day a membership ends.'),

    # EduCoach
    MailEvent('coach.booking_requested', 'mail/customer/coach_booking_requested.html',
              'New booking request from {{ student_name }}', description='To the coach when a student books.'),
    MailEvent('coach.booking_confirmed', 'mail/customer/coach_booking_confirmed.html',
              '{{ coach_name }} confirmed your session: complete your payment',
              description='To the student when the coach confirms.'),
    MailEvent('coach.booking_cancelled', 'mail/customer/coach_booking_cancelled.html',
              'Your session with {{ coach_name }} was cancelled', description='To the student when a booking is cancelled.'),
    MailEvent('coach.session_paid', 'mail/customer/coach_session_paid.html',
              '{{ student_name }} has paid for your session ({{ booking_id }})',
              description='To the coach when the student has paid.'),

    # EduQuest
    MailEvent('quest.order_received', 'mail/customer/quest_order_received.html',
              'We have received your EduQuest request ({{ reference }})', description='To the customer on a new request.'),
    MailEvent('quest.order_approved', 'mail/customer/quest_order_approved.html',
              'Your EduQuest order {{ reference }} is approved', description='To the customer; includes the pay link.'),
    MailEvent('quest.order_declined', 'mail/customer/quest_order_declined.html',
              'About your EduQuest request {{ reference }}', description='To the customer.'),
    MailEvent('quest.order_completed', 'mail/customer/quest_order_completed.html',
              'Your EduQuest order {{ reference }} is complete', description='To the customer.'),
    MailEvent('admin.quest_order_received', 'mail/admin/quest_order_received.html',
              '[EduMerc] New EduQuest request {{ reference }} to approve', audience='admin',
              description='New EduQuest request to review.'),
]

MAIL_EVENTS = {event.key: event for event in _EVENTS}


def get_event(key):
    try:
        return MAIL_EVENTS[key]
    except KeyError:
        raise KeyError(f'Unknown mail event {key!r}') from None
