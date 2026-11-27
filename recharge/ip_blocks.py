from ipaddress import ip_address

from django.conf import settings
from django.db import transaction
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET

from .models import BlockedIP
from .security import Problem, text_field, throttle
from .services import audit
from .views import canonical_ip, endpoint, ip


@require_GET
@ensure_csrf_cookie
def manage(request):
    response = render(request, 'ip_blocks.html', {'admin_section': 'ip-blocks'})
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    return response


@endpoint(['GET', 'POST'], staff=True)
def entries(request, data):
    if request.method == 'GET':
        return {'items': list(BlockedIP.objects.order_by('-created_at').values('address', 'reason', 'created_at'))}
    throttle('ip_block_changes', str(request.user.pk), 30, 600)
    try:
        address = canonical_ip(text_field(data, 'address', maximum=45))
    except ValueError:
        raise Problem('请输入一个有效的 IPv4 或 IPv6 地址。') from None
    with transaction.atomic():
        if data.get('action') == 'block':
            if address == ip(request) or any(ip_address(address) in net for net in settings.TRUSTED_PROXY_NETWORKS):
                raise Problem('不能封禁当前访问 IP 或可信代理 IP。')
            entry, created = BlockedIP.objects.get_or_create(
                address=address, defaults={'reason': text_field(data, 'reason')})
            if created:
                audit(request.user, 'ip.blocked', entry, address=address)
        elif data.get('action') == 'unblock':
            entry = BlockedIP.objects.select_for_update().filter(address=address).first()
            if entry is not None:
                audit(request.user, 'ip.unblocked', entry, address=address)
                entry.delete()
        else:
            raise Problem('未知的 IP 操作。')
    return {'ok': True}
