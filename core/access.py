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
def tenant_view(permission=None):
    def decorator(view):
        @login_required
        @wraps(view)
        def wrapped(request, slug, *args, **kwargs):
            request.tenant = get_object_or_404(Institute, slug=slug, membership__user=request.user)
            request.membership = Membership.objects.get(institute=request.tenant, user=request.user)
            request.permissions = PERMISSIONS[request.membership.role]
            if permission and permission not in request.permissions: raise PermissionDenied
            return view(request, *args, **kwargs)
        return wrapped
    return decorator
