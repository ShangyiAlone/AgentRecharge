"""支付卡池与出口 IP 的运营页面和接口。"""
from django.db.models import Count, Q
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET

from . import card_vault, proxy_pool
from .blog_views import operator_page
from .models import PaymentCard, ProxyEndpoint, RedemptionOrder
from .security import Problem
from .views import endpoint


@require_GET
@ensure_csrf_cookie
@operator_page
def payment_cards_page(request):
    response = render(request, 'payment_cards_admin.html')
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    return response


@require_GET
@ensure_csrf_cookie
@operator_page
def proxies_page(request):
    response = render(request, 'proxies_admin.html')
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    return response


@endpoint(['GET', 'POST'], staff=True)
def payment_cards(request, data):
    if request.method == 'GET':
        cards = PaymentCard.objects.order_by('status', '-created_at')
        status = request.GET.get('status', '')
        if status in PaymentCard.State.values:
            cards = cards.filter(status=status)
        return {
            'items': [card_vault.card_json(card) for card in cards[:500]],
            'stats': {
                'total': PaymentCard.objects.count(),
                'available': PaymentCard.objects.filter(status='available').count(),
                'reserved': PaymentCard.objects.filter(status='reserved').count(),
                'used': PaymentCard.objects.filter(status='used').count(),
            },
        }
    return {'card': card_vault.card_json(card_vault.create_card(request.user, data))}


@endpoint(['GET'], staff=True)
def payment_card_orders(request, data):
    orders = (RedemptionOrder.objects.filter(status__in=('queued', 'processing'))
              .order_by('-created_at')[:200])
    return {'items': [{
        'id': str(order.pk), 'plan': order.card.plan, 'status': order.status,
        'email_masked': card_vault.mask_email(card_vault.decrypt(order.email_encrypted)),
        'country': proxy_pool.session_country(order),
        'agent_id': str(order.agent_id) if order.agent_id else None,
        'agent_name': order.agent.name if order.agent_id else '',
        'has_card': PaymentCard.objects.filter(order=order).exists(),
        'created_at': order.created_at.isoformat(),
    } for order in orders]}


@endpoint(['POST'], staff=True)
def payment_card(request, data, pk):
    return {'card': card_vault.card_json(card_vault.update_card(request.user, pk, data))}


@endpoint(['POST'], staff=True)
def payment_card_reveal(request, data, pk):
    return {'card': card_vault.reveal_card(request.user, pk)}


@endpoint(['POST'], staff=True)
def payment_card_status(request, data, pk):
    action = data.get('action')
    if action not in ('disable', 'enable'):
        raise Problem('未知的支付卡操作。')
    return {'card': card_vault.card_json(card_vault.set_active(request.user, pk, action == 'enable'))}


@endpoint(['POST'], staff=True)
def payment_card_reserve(request, data, pk):
    return {'card': card_vault.card_json(card_vault.reserve_card(request.user, pk, data))}


@endpoint(['POST'], staff=True)
def payment_card_release(request, data, pk):
    return {'card': card_vault.card_json(card_vault.release_card(request.user, pk, data))}


@endpoint(['POST'], staff=True)
def payment_card_use(request, data, pk):
    return {'card': card_vault.card_json(card_vault.mark_used(request.user, pk, data))}


@endpoint(['GET', 'POST'], staff=True)
def proxies(request, data):
    if request.method == 'GET':
        items = (ProxyEndpoint.objects
                 .annotate(active_leases=Count('leases', filter=Q(leases__released_at__isnull=True)))
                 .order_by('status', 'country', 'label'))
        return {'items': [proxy_pool.proxy_json(proxy, proxy.active_leases) for proxy in items],
                'stats': {
                    'total': ProxyEndpoint.objects.count(),
                    'active': ProxyEndpoint.objects.filter(status='active').count(),
                    'paused': ProxyEndpoint.objects.filter(status='paused').count(),
                    'countries': sorted({p.country for p in ProxyEndpoint.objects.exclude(country='')}),
                }}
    return {'proxy': proxy_pool.proxy_json(proxy_pool.create_proxy(request.user, data))}


@endpoint(['POST'], staff=True)
def proxy(request, data, pk):
    return {'proxy': proxy_pool.proxy_json(proxy_pool.update_proxy(request.user, pk, data))}


@endpoint(['POST'], staff=True)
def proxy_status(request, data, pk):
    action = data.get('action')
    if action not in ('pause', 'activate'):
        raise Problem('未知的代理操作。')
    return {'proxy': proxy_pool.proxy_json(proxy_pool.set_active(request.user, pk, action == 'activate'))}


@endpoint(['POST'], staff=True)
def proxy_check(request, data, pk):
    return {'proxy': proxy_pool.proxy_json(proxy_pool.check_proxy(request.user, pk))}
