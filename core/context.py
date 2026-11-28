from django.conf import settings

def navigation(request):
    return {'tenant': getattr(request, 'tenant', None), 'membership': getattr(request, 'membership', None), 'permissions': getattr(request, 'permissions', set()), 'sandbox_enabled': settings.SANDBOX_ENABLED}
