"""
What to tell whom when something happens.

Callers report business events (a payment completed, a booking was confirmed);
this module builds the email content and hands it to the Mailer.
"""
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from .format import (  # noqa: F401  (re-exported for older imports)
    admin_url, display_name, first_name, fmt_date, fmt_time, frontend, money, to_display_tz,
)
from .mailer import Mailer

PAYMENT_TYPE_LABELS = {
    'SHOP': 'Shop order',
    'CLUB': 'Club membership',
    'QUEST': 'EduQuest order',
    'COACH': 'Coaching session',
    'TOPUP': 'Wallet top-up',
    'ORDER': 'Payment',
}


def linked_shop_orders(txn):
    return list(txn.shop_orders.all()) or list(txn.orders.all())


class NotificationService:
    # ------------------------------------------------------------------
    # Payments
    # ------------------------------------------------------------------
    @classmethod
    def payment_received(cls, txn):
        if linked_shop_orders(txn):
            return  # shop orders send their own confirmation (with the receipt) when they become paid
        context = cls.payment_context(txn)
        Mailer.send(
            'customer.payment_received', txn.user.email, context, user=txn.user, about=txn,
            dedupe_key=f'payment_received:{txn.pk}',
            attachments=[{'type': 'receipt', 'transaction': str(txn.pk)}],
        )
        Mailer.send_admin(
            'admin.payment_received',
            {**context, 'admin_button': {'text': 'Open in admin',
                                         'url': admin_url('admin:payments_transaction_change', txn.pk)}},
            title=f"{context['type_label']} payment received: {context['amount']}",
            body=f"{display_name(txn.user)} paid {context['amount']} ({txn.merchant_reference}).",
            link=reverse('admin:payments_transaction_change', args=[txn.pk]),
            about=txn, dedupe_key=f'admin_payment_received:{txn.pk}',
        )

    @classmethod
    def payment_failed(cls, txn):
        orders = linked_shop_orders(txn)
        if orders:
            from . import shop
            for order in orders:
                shop.payment_not_completed(order, reason='failed')
                failed = order.payment_attempts.filter(status='FAILED').count()
                if failed >= 3:
                    shop.payment_failing_for_staff(order, failed)
            return
        context = cls.payment_context(txn)
        Mailer.send(
            'customer.payment_failed', txn.user.email, context, user=txn.user, about=txn,
            dedupe_key=f'payment_failed:{txn.pk}',
        )

    @classmethod
    def payment_context(cls, txn):
        type_label = PAYMENT_TYPE_LABELS.get(txn.transaction_type, 'Payment')
        method = 'EduMerc wallet' if txn.payment_method == 'WALLET' else (txn.payment_method or 'PesaPal')
        context = {
            'name': first_name(txn.user),
            'reference': txn.merchant_reference,
            'amount': money(txn.amount, txn.currency),
            'type_label': type_label,
            'description': txn.description,
            'customer_name': display_name(txn.user),
            'customer_email': txn.user.email,
            'details': [
                {'label': 'For', 'value': txn.description},
                {'label': 'Amount', 'value': money(txn.amount, txn.currency)},
                {'label': 'Paid with', 'value': method},
                {'label': 'Date', 'value': fmt_date(txn.settled_at or timezone.now())},
                {'label': 'Reference', 'value': txn.merchant_reference},
            ],
            'headline': 'Payment received',
            'intro': f'Thank you. We have received your payment of {money(txn.amount, txn.currency)}.',
            'button': {'text': 'Go to my account', 'url': frontend('/profile')},
            'retry_button': {'text': 'Try again', 'url': frontend('/profile')},
        }
        kind = txn.transaction_type
        if kind == 'CLUB':
            sub = txn.club_subscriptions.select_related('club').first()
            if sub:
                expiry = fmt_date(to_display_tz(sub.expires_at).date()) if sub.expires_at else 'No end date'
                days = sub.club.subscription_duration_days
                paid_at = txn.settled_at or timezone.now()
                renewed = bool(sub.expires_at and days > 0 and
                               sub.expires_at - timedelta(days=days) > paid_at + timedelta(minutes=5))
                context.update(
                    eyebrow='Welcome',
                    headline=f'Welcome to {sub.club.name}',
                    subject_line=f'Welcome to {sub.club.name}: your membership is active',
                    intro=(f'Your membership is active{" until " + expiry if sub.expires_at else ""}. '
                           'Lessons, notes, practical projects and the discussion board are all open to you now.'),
                    button={'text': 'Open the club', 'url': frontend(f'/club/{sub.club_id}')},
                    retry_button={'text': 'Try again', 'url': frontend(f'/club/{sub.club_id}')},
                )
                if renewed:
                    context.update(
                        eyebrow='Renewed',
                        headline='Your membership is renewed',
                        subject_line=f'Your {sub.club.name} membership is renewed',
                        intro=(f'Thank you for renewing {sub.club.name}. Your new period follows straight on from '
                               f'the current one, so your access now runs until {expiry}.'),
                    )
                context['details'].insert(1, {'label': 'Access until', 'value': expiry})
        elif kind == 'QUEST':
            m_order = txn.material_orders.first()
            context.update(
                eyebrow='EduQuest',
                headline='Your EduQuest order is paid',
                subject_line=f'EduQuest order {m_order.reference} is paid' if m_order else 'Your EduQuest order is paid',
                intro=(f'Thank you. We have received your payment for order {m_order.reference}, and we are now '
                       f'preparing the materials for {m_order.school_name}.') if m_order else context['intro'],
                button={'text': 'View my EduQuest orders', 'url': frontend('/profile?tab=quest')},
                retry_button={'text': 'Pay for my order', 'url': frontend('/profile?tab=quest')},
            )
        elif kind == 'COACH':
            session = txn.coaching_sessions.select_related('coach__user').first()
            context.update(eyebrow='EduCoach', headline='Your session is paid')
            if session:
                coach = display_name(session.coach.user)
                context.update(
                    subject_line=f'Your session with {coach} is paid',
                    intro=(f'Thank you. Your session with {coach} on {fmt_date(session.date)} at '
                           f'{fmt_time(session.start_time)} is paid. Your coach will add the meeting link in '
                           'My Sessions before you start.'),
                )
            context.update(
                button={'text': 'View my sessions', 'url': frontend('/profile?tab=bookings')},
                retry_button={'text': 'Pay for my session', 'url': frontend('/profile?tab=bookings')},
            )
        elif kind == 'TOPUP':
            balance = getattr(getattr(txn.user, 'wallet', None), 'balance', None)
            context.update(
                eyebrow='Wallet',
                headline='Your wallet has been topped up',
                subject_line=f'{money(txn.amount, txn.currency)} added to your EduMerc wallet',
                intro=(f'{money(txn.amount, txn.currency)} has been added to your EduMerc wallet. '
                       'You can use it at checkout, on its own or together with another payment method.'),
                button={'text': 'View my wallet', 'url': frontend('/profile?tab=finance')},
                retry_button={'text': 'Top up again', 'url': frontend('/profile?tab=finance')},
            )
            if balance is not None:
                context.update(banner_label='New wallet balance', banner_amount=money(balance, txn.currency))
        return context

    # ------------------------------------------------------------------
    # EduCoach
    # ------------------------------------------------------------------
    @classmethod
    def coach_booking_requested(cls, session):
        coach_user = session.coach.user
        Mailer.send(
            'coach.booking_requested', coach_user.email, cls.booking_context(session, for_coach=True),
            user=coach_user, about=session, dedupe_key=f'coach_booking_requested:{session.pk}',
        )

    @classmethod
    def coach_booking_confirmed(cls, session):
        Mailer.send(
            'coach.booking_confirmed', session.student.email, cls.booking_context(session),
            user=session.student, about=session, dedupe_key=f'coach_booking_confirmed:{session.pk}', dedupe_hours=1,
        )

    @classmethod
    def coach_booking_cancelled(cls, session):
        context = cls.booking_context(session)
        context['button'] = {'text': 'Find a coach', 'url': frontend('/educoach')}
        Mailer.send(
            'coach.booking_cancelled', session.student.email, context,
            user=session.student, about=session, dedupe_key=f'coach_booking_cancelled:{session.pk}', dedupe_hours=1,
        )

    @classmethod
    def coach_session_paid(cls, session):
        coach_user = session.coach.user
        Mailer.send(
            'coach.session_paid', coach_user.email, cls.booking_context(session, for_coach=True),
            user=coach_user, about=session, dedupe_key=f'coach_session_paid:{session.pk}',
        )

    @staticmethod
    def booking_context(session, for_coach=False):
        coach_name = display_name(session.coach.user)
        student_name = display_name(session.student)
        return {
            'name': first_name(session.coach.user) if for_coach else first_name(session.student),
            'booking_id': session.booking_id,
            'coach_name': coach_name,
            'student_name': student_name,
            'details': [
                {'label': 'Booking ID', 'value': session.booking_id},
                {'label': 'Student' if for_coach else 'Coach', 'value': student_name if for_coach else coach_name},
                {'label': 'Date', 'value': fmt_date(session.date)},
                {'label': 'Time', 'value': f'{fmt_time(session.start_time)} – {fmt_time(session.end_time)}'},
                {'label': 'Duration', 'value': f'{session.duration} hour{"s" if session.duration != 1 else ""}'},
                {'label': 'Price', 'value': money(session.total_price)},
            ],
            'note': session.note,
            'button': {
                'text': 'View my appointments' if for_coach else 'Pay for my session',
                'url': frontend('/profile?tab=appointments' if for_coach else '/profile?tab=bookings'),
            },
        }

    # ------------------------------------------------------------------
    # EduQuest
    # ------------------------------------------------------------------
    @classmethod
    def quest_order_received(cls, m_order):
        context = cls.quest_context(m_order)
        Mailer.send(
            'quest.order_received', cls.quest_email(m_order), context, user=m_order.user, about=m_order,
            dedupe_key=f'quest_order_received:{m_order.pk}',
        )
        Mailer.send_admin(
            'admin.quest_order_received',
            {**context, 'admin_button': {'text': 'Review in admin',
                                         'url': admin_url('admin:eduquest_materialorder_change', m_order.pk)}},
            title=f'New EduQuest request {m_order.reference}',
            body=f'{m_order.school_name or display_name(m_order.user)} – {m_order.total_sets} sets, '
                 f'{money(m_order.estimated_amount)}. Awaiting approval.',
            link=reverse('admin:eduquest_materialorder_change', args=[m_order.pk]),
            about=m_order, dedupe_key=f'admin_quest_order_received:{m_order.pk}',
        )

    @classmethod
    def quest_order_approved(cls, m_order):
        cls._quest('quest.order_approved', m_order)

    @classmethod
    def quest_order_declined(cls, m_order):
        cls._quest('quest.order_declined', m_order)

    @classmethod
    def quest_order_completed(cls, m_order):
        cls._quest('quest.order_completed', m_order)

    @classmethod
    def _quest(cls, event_key, m_order):
        Mailer.send(
            event_key, cls.quest_email(m_order), cls.quest_context(m_order), user=m_order.user, about=m_order,
            dedupe_key=f'{event_key}:{m_order.pk}', dedupe_hours=1,
        )

    @staticmethod
    def quest_email(m_order):
        return m_order.email or m_order.user.email

    @staticmethod
    def quest_context(m_order):
        details = [
            {'label': 'Order ref', 'value': m_order.reference},
            {'label': 'School', 'value': m_order.school_name},
            {'label': 'Total sets', 'value': str(m_order.total_sets)},
            {'label': 'Amount', 'value': money(m_order.estimated_amount)},
        ]
        if m_order.session:
            details.append({'label': 'Term', 'value': m_order.get_session_display()})
        if m_order.expected_delivery_date:
            details.append({'label': 'Expected delivery', 'value': fmt_date(m_order.expected_delivery_date)})
        return {
            'name': first_name(m_order.user),
            'reference': m_order.reference,
            'school_name': m_order.school_name,
            'amount': money(m_order.estimated_amount),
            'details': details,
            'button': {'text': 'View my EduQuest orders', 'url': frontend('/profile?tab=quest')},
            'pay_button': {'text': 'Pay for this order', 'url': frontend('/profile?tab=quest')},
            'steps_received': [
                {'label': 'Request received', 'done': True},
                {'label': 'Approval', 'current': True},
                {'label': 'Payment'},
                {'label': 'Delivery'},
            ],
        }
