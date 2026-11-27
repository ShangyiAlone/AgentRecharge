"""按国家维护的出口代理池与订单租约。

订单开始履约时按会话国家自动挑选一条空闲代理并创建租约；浏览器助手拿到任务后
用这条代理启动付款浏览器。订单完成、关闭或失败时释放租约，代理可以继续给下一单使用。
"""
import ipaddress
import json
import socket
import time
import urllib.error
import urllib.request
from django.db import transaction
from django.utils import timezone

from .models import ProxyEndpoint, ProxyLease, RedemptionOrder
from .security import Problem, decrypt, encrypt, text_field, throttle
from .services import audit

MAX_PROXIES = 500
CHECK_URL = 'https://api.ipify.org?format=json'


def normalize_country(value):
    value = str(value or '').strip().upper()
    if value and (len(value) != 2 or not value.isalpha()):
        raise Problem('国家代码请填写两位字母，例如 PH。')
    return value


def session_country(order):
    value = str((order.session_regions or {}).get('country', '')).strip().upper()
    return value if len(value) == 2 and value.isalpha() else ''


def _host(value):
    value = str(value or '').strip().lower()
    if not value or len(value) > 120:
        raise Problem('代理主机格式不正确。')
    if any(char.isspace() or ord(char) < 33 or ord(char) == 127 for char in value):
        raise Problem('代理主机格式不正确。')
    return value


def _port(value):
    if type(value) is not int or not 1 <= value <= 65535:
        raise Problem('代理端口应为 1–65535 的整数。')
    return value


def _credentials(data, field):
    value = data.get(field)
    if value in (None, ''):
        return ''
    if not isinstance(value, str) or len(value) > 200 or any(ord(char) < 32 for char in value):
        raise Problem('代理账号或密码格式不正确。')
    return value


def proxy_json(proxy, leases=0):
    return {
        'id': str(proxy.pk), 'label': proxy.label, 'protocol': proxy.protocol,
        'host': proxy.host, 'port': proxy.port, 'country': proxy.country, 'city': proxy.city,
        'provider': proxy.provider, 'status': proxy.status, 'max_concurrency': proxy.max_concurrency,
        'has_auth': bool(proxy.username_encrypted),
        'active_leases': leases,
        'last_used_at': proxy.last_used_at.isoformat() if proxy.last_used_at else None,
        'last_checked_at': proxy.last_checked_at.isoformat() if proxy.last_checked_at else None,
        'last_check_ok': proxy.last_check_ok, 'last_check_message': proxy.last_check_message,
        'latency_ms': proxy.latency_ms, 'note': proxy.note,
        'created_at': proxy.created_at.isoformat(),
    }


def proxy_job(proxy):
    """只下发给已配对的本地助手，包含解密后的代理账号。"""
    if proxy is None:
        return None
    return {
        'id': str(proxy.pk), 'protocol': proxy.protocol, 'host': proxy.host, 'port': proxy.port,
        'country': proxy.country,
        'username': decrypt(proxy.username_encrypted) if proxy.username_encrypted else '',
        'password': decrypt(proxy.password_encrypted) if proxy.password_encrypted else '',
    }


@transaction.atomic
def create_proxy(actor, data):
    throttle('proxy_create', str(actor.pk), 60, 600)
    if ProxyEndpoint.objects.count() >= MAX_PROXIES:
        raise Problem('代理数量已达上限。')
    label = text_field(data, 'label', 1, 60)
    protocol = data.get('protocol', 'http')
    if protocol not in dict(ProxyEndpoint.PROTOCOLS):
        raise Problem('代理协议只支持 HTTP、HTTPS 或 SOCKS5。')
    username = _credentials(data, 'username')
    password = _credentials(data, 'password')
    if protocol == 'socks5' and (username or password):
        raise Problem('SOCKS5 代理只支持无账号密码的出口。')
    if password and not username:
        raise Problem('填写代理密码时必须同时填写账号。')
    concurrency = data.get('max_concurrency', 1)
    if type(concurrency) is not int or not 1 <= concurrency <= 10:
        raise Problem('同时处理订单数应为 1–10。')
    proxy = ProxyEndpoint.objects.create(
        label=label, protocol=protocol, host=_host(data.get('host')), port=_port(data.get('port')),
        username_encrypted=encrypt(username) if username else '',
        password_encrypted=encrypt(password) if password else '',
        country=normalize_country(data.get('country')), city=text_field(data, 'city', 0, 60) if data.get('city') else '',
        provider=text_field(data, 'provider', 0, 60) if data.get('provider') else '',
        max_concurrency=concurrency,
        note=text_field(data, 'note', 0, 240) if data.get('note') else '',
        created_by=actor,
    )
    audit(actor, 'proxy.created', proxy, host=proxy.host, port=proxy.port, country=proxy.country)
    return proxy


@transaction.atomic
def update_proxy(actor, pk, data):
    throttle('proxy_update', str(actor.pk), 120, 600)
    proxy = ProxyEndpoint.objects.select_for_update().get(pk=pk)
    if 'label' in data:
        proxy.label = text_field(data, 'label', 1, 60)
    if 'protocol' in data:
        if data['protocol'] not in dict(ProxyEndpoint.PROTOCOLS):
            raise Problem('代理协议只支持 HTTP、HTTPS 或 SOCKS5。')
        proxy.protocol = data['protocol']
        if proxy.protocol == 'socks5' and (proxy.username_encrypted or proxy.password_encrypted):
            raise Problem('SOCKS5 代理只支持无账号密码的出口。')
    if 'host' in data:
        proxy.host = _host(data['host'])
    if 'port' in data:
        proxy.port = _port(data['port'])
    if 'username' in data:
        username = _credentials(data, 'username')
        proxy.username_encrypted = encrypt(username) if username else ''
        if not username:
            proxy.password_encrypted = ''
    if 'password' in data and data.get('password'):
        password = _credentials(data, 'password')
        if not proxy.username_encrypted:
            raise Problem('填写代理密码时必须同时填写账号。')
        proxy.password_encrypted = encrypt(password)
    if 'country' in data:
        proxy.country = normalize_country(data.get('country'))
    if 'city' in data:
        proxy.city = text_field(data, 'city', 0, 60) if data.get('city') else ''
    if 'provider' in data:
        proxy.provider = text_field(data, 'provider', 0, 60) if data.get('provider') else ''
    if 'max_concurrency' in data:
        concurrency = data['max_concurrency']
        if type(concurrency) is not int or not 1 <= concurrency <= 10:
            raise Problem('同时处理订单数应为 1–10。')
        proxy.max_concurrency = concurrency
    if 'note' in data:
        proxy.note = text_field(data, 'note', 0, 240) if data.get('note') else ''
    proxy.save()
    audit(actor, 'proxy.updated', proxy, host=proxy.host, port=proxy.port)
    return proxy


def set_active(actor, pk, active):
    with transaction.atomic():
        proxy = ProxyEndpoint.objects.select_for_update().get(pk=pk)
        proxy.status = 'active' if active else 'paused'
        proxy.save(update_fields=['status', 'updated_at'])
    audit(actor, 'proxy.enabled' if active else 'proxy.paused', proxy, host=proxy.host, port=proxy.port)
    return proxy


def _public_address(host, port):
    """Reject private targets: the check runs from the server, never from the operator's Mac."""
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except OSError:
        raise Problem('无法解析代理主机。') from None
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if address.is_private or address.is_loopback or address.is_link_local or address.is_reserved:
            raise Problem('代理主机解析到内网地址，服务器不会连接它。')


def check_proxy(actor, pk):
    throttle('proxy_check', str(actor.pk), 60, 600)
    proxy = ProxyEndpoint.objects.get(pk=pk)
    started = time.monotonic()
    ok, message, latency = False, '', None
    if proxy.protocol == 'socks5':
        try:
            _public_address(proxy.host, proxy.port)
            with socket.create_connection((proxy.host, proxy.port), timeout=8):
                ok, message = True, '端口可连接（SOCKS5 未做业务探测）'
        except (OSError, Problem) as error:
            message = getattr(error, 'message', '无法连接代理端口')
    else:
        try:
            _public_address(proxy.host, proxy.port)
            scheme = 'https' if proxy.protocol == 'https' else 'http'
            auth = ''
            if proxy.username_encrypted:
                from urllib.parse import quote
                user = quote(decrypt(proxy.username_encrypted), safe='')
                secret = quote(decrypt(proxy.password_encrypted), safe='') if proxy.password_encrypted else ''
                auth = f'{user}:{secret}@'
            url = f'{scheme}://{auth}{proxy.host}:{proxy.port}'
            handler = urllib.request.ProxyHandler({'http': url, 'https': url})
            opener = urllib.request.build_opener(handler)
            request = urllib.request.Request(CHECK_URL, headers={'User-Agent': 'AgentRecharge-ProxyCheck/1.0'})
            with opener.open(request, timeout=8) as response:
                payload = json.loads(response.read(2000).decode('utf-8', 'replace'))
            ip = str(payload.get('ip', ''))[:60]
            ok, message = True, f'出口 IP {ip}' if ip else '代理可用'
        except (urllib.error.URLError, OSError, ValueError, Problem) as error:
            message = (getattr(error, 'message', None) or getattr(error, 'reason', None) or '代理不可用')
            message = str(message)[:120]
    latency = int((time.monotonic() - started) * 1000)
    proxy.last_checked_at = timezone.now()
    proxy.last_check_ok = ok
    proxy.last_check_message = message
    proxy.latency_ms = latency
    proxy.save(update_fields=['last_checked_at', 'last_check_ok', 'last_check_message', 'latency_ms', 'updated_at'])
    audit(actor, 'proxy.checked', proxy, ok=ok, latency_ms=latency)
    return proxy


def _free_proxy(queryset):
    for proxy in queryset:
        active = proxy.leases.filter(released_at__isnull=True).count()
        if active < proxy.max_concurrency:
            return proxy
    return None


@transaction.atomic
def assign_proxy(actor, order, proxy_id=None):
    """Pick and lease one proxy for this order. Returns None when no proxy is configured."""
    order = RedemptionOrder.objects.select_for_update().get(pk=order.pk)
    existing = order.proxy_leases.filter(released_at__isnull=True).first()
    if existing:
        return order.proxy
    if not ProxyEndpoint.objects.filter(status='active').exists():
        return None
    country = session_country(order)
    # Lock candidate rows so two orders cannot lease the last slot concurrently.
    candidates = ProxyEndpoint.objects.select_for_update().filter(status='active')
    if proxy_id:
        candidates = candidates.filter(pk=proxy_id)
    elif country:
        candidates = candidates.filter(country__in=(country, ''))
    proxy = _free_proxy(candidates.order_by('last_used_at', 'created_at'))
    if proxy is None:
        if proxy_id:
            raise Problem('所选代理不可用或已满。', 409)
        if country:
            raise Problem(f'没有可用的 {country} 代理，请先在代理管理中添加或释放。', 409)
        raise Problem('没有可用代理，请先在代理管理中添加。', 409)
    ProxyLease.objects.create(proxy=proxy, order=order, operator=actor)
    proxy.last_used_at = timezone.now()
    proxy.save(update_fields=['last_used_at', 'updated_at'])
    order.proxy = proxy
    order.proxy_assigned_at = timezone.now()
    order.save(update_fields=['proxy', 'proxy_assigned_at', 'updated_at'])
    audit(actor, 'proxy.leased', order, proxy=str(proxy.pk), country=proxy.country)
    return proxy


def release_proxy(order, outcome='ok', error=''):
    now = timezone.now()
    leases = list(order.proxy_leases.filter(released_at__isnull=True))
    for lease in leases:
        lease.released_at = now
        lease.outcome = outcome
        lease.error = str(error or '')[:240]
        lease.save(update_fields=['released_at', 'outcome', 'error'])
    if leases:
        audit(None, 'proxy.released', order, outcome=outcome)


def active_lease_count(proxy):
    return proxy.leases.filter(released_at__isnull=True).count()
