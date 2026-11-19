from django.http import JsonResponse

from .models import BlockedIP
from .views import client_address


class SecurityHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path_info
        internal = path in ('/healthz', '/api/session', '/admin') or path.startswith(
            ('/static/', '/admin/', '/api/admin/', '/api/ops/'))
        address = None if internal else client_address(request)
        if address and BlockedIP.objects.filter(address=address).exists():
            response = JsonResponse({'error': '此 IP 已被限制访问。'}, status=403)
        else:
            response = self.get_response(request)
        response['Content-Security-Policy'] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'none'"
        )
        response['X-Frame-Options'] = 'DENY'
        response['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=(), payment=()'
        if not request.path.startswith('/static/'):
            response['Cache-Control'] = 'no-store, private'
        return response
