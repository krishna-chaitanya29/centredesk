"""Shared student fee dues classification and WhatsApp reminder builders.

All fee screens, dashboards, public portals, 1-on-1 WhatsApp links, and bulk
WhatsApp campaigns must classify student invoices and compose reminders through
these helpers so future installments are never conflated with overdue/payable-now
balances.
"""
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.utils import timezone
from .whatsapp import click_to_chat

ZERO = Decimal('0.00')


def institute_local_date(institute=None):
    """Return the applicable local date for the institute (defaults to project localdate)."""
    # Currently all CentreDesk institutes operate under the project local timezone (Asia/Kolkata).
    return timezone.localdate()


def classify_student_dues(invoices, *, today=None):
    """Classify a student's invoices into overdue, due today, upcoming, payable now, and total outstanding.

    Expects iterable of ``Invoice`` objects (ideally with ``payments`` prefetched).
    Deduplicates by ``invoice.pk`` so batch joins never double-count an invoice.
    Respects existing ``Invoice.balance`` (confirmed payments only, waived -> 0,
    refunded/rejected excluded from paid, pending_confirmation excluded from paid)
    and ``Invoice.available_balance`` (balance minus pending confirmation).
    """
    ref_today = today or institute_local_date()
    deduped = {}
    unsaved = []
    for inv in invoices:
        if inv.pk is not None:
            deduped[inv.pk] = inv
        else:
            unsaved.append(inv)
    ordered = sorted(list(deduped.values()) + unsaved, key=lambda i: (i.due_date, i.pk or 0))

    billed_total = ZERO
    paid_total = ZERO
    overdue_amount = ZERO
    due_today_amount = ZERO
    upcoming_amount = ZERO
    pending_confirmation_amount = ZERO
    available_overdue = ZERO
    available_due_today = ZERO
    available_upcoming = ZERO

    overdue_invoices = []
    due_today_invoices = []
    upcoming_invoices = []
    unpaid_invoices = []

    for inv in ordered:
        if not inv.waived:
            billed_total += inv.amount
        paid_total += inv.paid
        bal = inv.balance
        if bal <= ZERO:
            continue
        avail = inv.available_balance
        pending_conf = ZERO if inv.waived else inv.pending_confirmation_amount
        pending_confirmation_amount += pending_conf
        unpaid_invoices.append(inv)

        if inv.due_date < ref_today:
            overdue_amount += bal
            available_overdue += avail
            overdue_invoices.append(inv)
        elif inv.due_date == ref_today:
            due_today_amount += bal
            available_due_today += avail
            due_today_invoices.append(inv)
        else:
            upcoming_amount += bal
            available_upcoming += avail
            upcoming_invoices.append(inv)

    payable_now_invoices = overdue_invoices + due_today_invoices
    payable_now_amount = overdue_amount + due_today_amount
    total_outstanding = overdue_amount + due_today_amount + upcoming_amount
    available_payable_now = available_overdue + available_due_today
    available_total_outstanding = available_payable_now + available_upcoming

    earliest_overdue_due_date = overdue_invoices[0].due_date if overdue_invoices else None
    earliest_due_today_date = due_today_invoices[0].due_date if due_today_invoices else None
    earliest_payable_due_date = payable_now_invoices[0].due_date if payable_now_invoices else None
    earliest_unpaid_due_date = unpaid_invoices[0].due_date if unpaid_invoices else None

    next_installment_date = upcoming_invoices[0].due_date if upcoming_invoices else None
    if next_installment_date is not None:
        next_installment_invoices = [inv for inv in upcoming_invoices if inv.due_date == next_installment_date]
        next_installment_amount = sum((inv.balance for inv in next_installment_invoices), ZERO)
        next_installment_count = len(next_installment_invoices)
    else:
        next_installment_invoices = []
        next_installment_amount = ZERO
        next_installment_count = 0

    collectible_invoices = [inv for inv in unpaid_invoices if inv.available_balance > ZERO]
    next_collectible = collectible_invoices[0] if collectible_invoices else None

    if billed_total == ZERO:
        due_state = 'No bills'
    elif total_outstanding == ZERO:
        due_state = 'Paid'
    elif overdue_amount > ZERO:
        due_state = 'Overdue'
    elif due_today_amount > ZERO:
        due_state = 'Due today'
    else:
        due_state = 'Upcoming'

    return {
        'today': ref_today,
        'billed_total': billed_total,
        'paid_total': paid_total,
        'overdue_amount': overdue_amount,
        'due_today_amount': due_today_amount,
        'upcoming_amount': upcoming_amount,
        'payable_now_amount': payable_now_amount,
        'total_outstanding': total_outstanding,
        'pending_confirmation_amount': pending_confirmation_amount,
        'available_overdue': available_overdue,
        'available_due_today': available_due_today,
        'available_payable_now': available_payable_now,
        'available_upcoming': available_upcoming,
        'available_total_outstanding': available_total_outstanding,
        'overdue_count': len(overdue_invoices),
        'due_today_count': len(due_today_invoices),
        'upcoming_count': len(upcoming_invoices),
        'payable_now_count': len(payable_now_invoices),
        'unpaid_count': len(unpaid_invoices),
        'earliest_overdue_due_date': earliest_overdue_due_date,
        'earliest_due_today_date': earliest_due_today_date,
        'earliest_payable_due_date': earliest_payable_due_date,
        'earliest_unpaid_due_date': earliest_unpaid_due_date,
        'next_installment_date': next_installment_date,
        'next_installment_amount': next_installment_amount,
        'next_installment_count': next_installment_count,
        'next_collectible_id': next_collectible.pk if next_collectible else None,
        'next_collectible_number': next_collectible.number if next_collectible else (unpaid_invoices[0].number if unpaid_invoices else ''),
        'due_state': due_state,
        'overdue_invoices': overdue_invoices,
        'due_today_invoices': due_today_invoices,
        'payable_now_invoices': payable_now_invoices,
        'upcoming_invoices': upcoming_invoices,
        'next_installment_invoices': next_installment_invoices,
        'unpaid_invoices': unpaid_invoices,
        'collectible_invoices': collectible_invoices,
    }


def _pay_link_suffix(portal_url):
    return f' View & pay here: {portal_url}' if portal_url else ''


def build_standard_due_reminder_text(*, institute, student, dues, portal_url=''):
    """Compose the standard due reminder requesting ONLY payable_now_amount.

    Returns '' when nothing is overdue or due today (never requests upcoming fees).
    """
    payable_now = dues['payable_now_amount']
    if payable_now <= ZERO:
        return ''
    overdue_amt = dues['overdue_amount']
    due_today_amt = dues['due_today_amount']
    today_str = dues['today'].strftime('%d %b %Y')
    if overdue_amt > ZERO and due_today_amt > ZERO:
        oldest_str = dues['earliest_overdue_due_date'].strftime('%d %b %Y')
        due_phrase = (
            f'due now (₹{overdue_amt:.2f} overdue since {oldest_str}'
            f' + ₹{due_today_amt:.2f} due today {today_str})'
        )
    elif overdue_amt > ZERO:
        oldest_dt = dues['earliest_overdue_due_date']
        distinct_dates = {inv.due_date for inv in dues['overdue_invoices']}
        if len(distinct_dates) == 1:
            due_phrase = f"overdue (due {oldest_dt.strftime('%d %b %Y')})"
        else:
            due_phrase = f"overdue (oldest due {oldest_dt.strftime('%d %b %Y')})"
    else:
        due_phrase = f'due today ({today_str})'
    return (
        f'Hi {student.name}, fee reminder from {institute.name}: '
        f'₹{payable_now:.2f} {due_phrase} for {student.name} ({student.code}).'
        f'{_pay_link_suffix(portal_url)}'
    )


def build_upcoming_installment_reminder_text(*, institute, student, dues, portal_url=''):
    """Compose an upcoming installment reminder stating its own amount and future due date."""
    next_amt = dues['next_installment_amount']
    next_dt = dues['next_installment_date']
    if next_amt <= ZERO or next_dt is None:
        return ''
    return (
        f'Hi {student.name}, upcoming fee installment notice from {institute.name}: '
        f'₹{next_amt:.2f} for {student.name} ({student.code}) is due on {next_dt.strftime("%d %b %Y")}.'
        f'{_pay_link_suffix(portal_url)}'
    )


def build_invoice_reminder_text(*, institute, invoice, portal_url='', today=None):
    """Compose a reminder for a single invoice according to its own due date vs today."""
    bal = invoice.balance
    if bal <= ZERO:
        return ''
    ref_today = today or institute_local_date(institute)
    student = invoice.student
    due_str = invoice.due_date.strftime('%d %b %Y')
    if invoice.due_date < ref_today:
        return (
            f'Hi {student.name}, fee reminder from {institute.name}: '
            f'₹{bal:.2f} overdue (due {due_str}) for {student.name} ({student.code}) — '
            f'{invoice.number} ({invoice.description}).{_pay_link_suffix(portal_url)}'
        )
    if invoice.due_date == ref_today:
        return (
            f'Hi {student.name}, fee reminder from {institute.name}: '
            f'₹{bal:.2f} due today ({due_str}) for {student.name} ({student.code}) — '
            f'{invoice.number} ({invoice.description}).{_pay_link_suffix(portal_url)}'
        )
    return (
        f'Hi {student.name}, upcoming fee installment notice from {institute.name}: '
        f'₹{bal:.2f} for {student.name} ({student.code}) — {invoice.number} ({invoice.description}) '
        f'is due on {due_str}.{_pay_link_suffix(portal_url)}'
    )


def build_wa_link(phone, message):
    """Build a wa.me click-to-chat URL safely, returning '' when phone or message is invalid/empty."""
    if not phone or not message:
        return ''
    try:
        return click_to_chat(phone, message)
    except ValidationError:
        return ''


def summarize_invoices(invoices):
    """Compute gross billed, waived, net collectible, confirmed collected, due, and collection rate.

    Deduplicates invoices by ``invoice.pk`` so multi-batch views never double-count.
    For partially paid + waived invoices (e.g. ₹5,000 bill, ₹2,000 paid, ₹3,000 waived):
      - gross_billed = ₹5,000
      - waived_amount = ₹3,000
      - net_collectible = ₹2,000
      - collected = ₹2,000
      - pending = ₹0
      - collection_pct = 100%
    """
    deduped = {}
    unsaved = []
    for inv in invoices:
        if inv.pk is not None:
            deduped[inv.pk] = inv
        else:
            unsaved.append(inv)
    gross_billed = ZERO
    waived_amount = ZERO
    collected = ZERO
    pending = ZERO
    for inv in list(deduped.values()) + unsaved:
        paid = inv.paid
        gross_billed += inv.amount
        collected += paid
        if inv.waived:
            waived_amount += max(ZERO, inv.amount - paid)
        else:
            pending += inv.balance
    net_collectible = max(ZERO, gross_billed - waived_amount)
    if net_collectible > ZERO:
        collection_pct = min(100, round(collected * 100 / net_collectible))
    else:
        collection_pct = 100 if collected > ZERO else 0
    return {
        'gross_billed': gross_billed,
        'waived_amount': waived_amount,
        'net_collectible': net_collectible,
        'collected': collected,
        'pending': pending,
        'collection_pct': collection_pct,
    }
