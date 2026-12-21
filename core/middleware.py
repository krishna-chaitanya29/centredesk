class SecurityHeadersMiddleware:
    """Attach strict CSP, Permissions-Policy, anti-clone, and private cache headers."""

    PRIVATE_PREFIXES = ('/i/', '/platform/', '/accounts/', '/pay/', '/signup/')

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

        if 'Content-Security-Policy' not in response:
            response['Content-Security-Policy'] = (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: blob:; "
                "font-src 'self' data:; "
                "connect-src 'self'; "
                "manifest-src 'self'; "
                "worker-src 'self'; "
                "object-src 'none'; "
                "frame-ancestors 'none'; "
                "base-uri 'self'; "
                "form-action 'self' https:"
            )

        if 'Permissions-Policy' not in response:
            response['Permissions-Policy'] = (
                'camera=(self), microphone=(), geolocation=(), payment=(self), usb=(), interest-cohort=()'
            )

        path = request.path or ''
        if not path.startswith('/health/'):
            is_private = any(path.startswith(prefix) for prefix in self.PRIVATE_PREFIXES)
            cached_user = getattr(request, '_cached_user', None)
            is_auth = cached_user is not None and getattr(cached_user, 'is_authenticated', False)
            if is_private or is_auth:
                response.setdefault('X-Robots-Tag', 'noindex, nofollow, noarchive')
                if 'Cache-Control' not in response:
                    response['Cache-Control'] = 'no-store, no-cache, must-revalidate, private'
                    response['Pragma'] = 'no-cache'

        return response
