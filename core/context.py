from django.conf import settings
from django.db.models import Q
from .models import PlatformAlert

def navigation(request):
    tenant = getattr(request, 'tenant', None)
    alerts = []
    if tenant:
        alerts = list(PlatformAlert.objects.filter(active=True).filter(Q(target_all=True) | Q(target_institutes=tenant)).distinct()[:5])
    elif getattr(request, 'user', None) and request.user.is_authenticated:
        alerts = list(PlatformAlert.objects.filter(active=True, target_all=True)[:5])
    return {'tenant': tenant, 'membership': getattr(request, 'membership', None), 'permissions': getattr(request, 'permissions', set()), 'sandbox_enabled': settings.SANDBOX_ENABLED, 'platform_alerts': alerts}
