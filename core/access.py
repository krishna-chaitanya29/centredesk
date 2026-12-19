from functools import wraps
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404
from .models import Institute, Membership

PERMISSIONS = {
    'owner': {'records', 'attendance', 'finance', 'team', 'subscription', 'audit', 'messaging', 'messaging_settings'},
    'manager': {'records', 'attendance', 'finance', 'audit', 'messaging'},
    'teacher': {'attendance'},
    'accountant': {'finance'},
    'viewer': set(),
}

# Granular permissions an owner can assign/revoke per non-owner team member.
# Owner-only permissions (team, subscription, messaging_settings) cannot be delegated.
ASSIGNABLE_PERMISSIONS = [
    ('attendance', 'Attendance', 'Mark daily roll call & view history'),
    ('records', 'Records & ops', 'Students, batches, schedule, enquiries & settings'),
    ('finance', 'Fees & reports', 'Collect fees, invoices, receipts & monthly exports'),
    ('messaging', 'WhatsApp', 'Send broadcasts & fee reminders'),
    ('audit', 'Activity log', 'Read-only view of audit trail'),
]
ASSIGNABLE_KEYS = {key for key, _, _ in ASSIGNABLE_PERMISSIONS}


def tenant_view(permission=None):
    def decorator(view):
        @login_required
        @wraps(view)
        def wrapped(request, slug, *args, **kwargs):
            request.tenant = get_object_or_404(Institute, slug=slug, membership__user=request.user)
            request.membership = Membership.objects.select_related('person').get(institute=request.tenant, user=request.user)
            request.permissions = request.membership.effective_permissions()
            if permission and permission not in request.permissions:
                raise PermissionDenied
            return view(request, *args, **kwargs)
        return wrapped
    return decorator
