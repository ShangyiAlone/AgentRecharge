import time
from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.db.models.functions import Length
from django.middleware.csrf import get_token
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET
from . import redemption as service
from .address_source import fetch_ohio_address
from .catalog_views import available_products
from .models import BrowserAgent, RedeemCard, RedemptionOrder
from .security import Problem, cents_field, digest, password_field, text_field, throttle, verify_totp
from .views import endpoint, ip, page_json

# Public links from the ChatGPT pricing page. The card preserves the purchased
# plan name even if the product is later renamed in the catalog.
CHATGPT_PRO_UPGRADE = 'https://chatgpt.com/?default_tab=personal&highlight_plan=pro&ifpazk=1k0d2'
CHATGPT_PRODUCT_UPGRADES = {
    'ChatGPT Go 月度充值': ('ChatGPT Go', 'https://chatgpt.com/explore/go'),
    'ChatGPT Plus 月度充值': (
        'ChatGPT Plus', 'https://chatgpt.com/?default_tab=personal&highlight_plan=plus&ifpazk=ioaj',
    ),
    'ChatGPT Pro 100 月度充值': ('ChatGPT Pro 100', CHATGPT_PRO_UPGRADE),
    'ChatGPT Pro 200 月度充值': ('ChatGPT Pro 200', CHATGPT_PRO_UPGRADE),
    'ChatGPT Pro 500 月度充值': ('ChatGPT Pro 500', CHATGPT_PRO_UPGRADE),
}


@require_GET
@ensure_csrf_cookie
def index(request):
    return render(request, 'index.html')

@require_GET
@ensure_csrf_cookie
def admin(request):
    response = render(request, 'admin.html')
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    return response

@ensure_csrf_cookie
@endpoint(['GET'])
def session(request, data):
    return {'csrf': get_token(request), 'support': settings.SUPPORT_CONTACT,
            'operator': {'username': request.user.username,
                         'mfa_fresh': time.time()-request.session.get('operator_mfa_at', 0) <= settings.OPERATOR_SESSION_SECONDS}
            if request.user.is_authenticated and request.user.is_staff else None}

@sensitive_variables('data', 'password')
@endpoint(['POST'])
def admin_login(request, data):
    username = text_field(data, 'username', 3, 32).lower()
    password = password_field(data)
    throttle('admin_login_ip', ip(request), 30, 600)
    throttle('admin_login_user', username, 8, 600)
    user = authenticate(request, username=username, password=password)
    if not user or not user.is_staff or not verify_totp(user, data.get('totp', '')):
        raise Problem('管理员账号、密码或动态验证码错误。', 401)
    request.session.flush()
    login(request, user)
    request.session['operator_mfa_at'] = time.time()
    request.session.set_expiry(settings.OPERATOR_SESSION_SECONDS)
    service.audit(user, 'admin.login', user)
    return {'operator': {'username': user.username, 'mfa_fresh': True}, 'csrf': get_token(request)}

@endpoint(['POST'], staff=True)
def admin_logout(request, data):
    logout(request)
    return {'csrf': get_token(request), 'ok': True}

def grant_card(request):
    grant = request.session.get('redemption_grant', {})
    if grant.get('expires', 0) <= time.time():
        raise Problem('卡密验证已过期，请重新验证卡密。', 401)
    return grant['card_id']

@endpoint(['GET'])
def state(request, data):
    receipt = request.session.get('redemption_receipt')
    if receipt:
        order = RedemptionOrder.objects.select_related('card').filter(pk=receipt).first()
        if order:
            return {'order': service.order_json(order)}
    grant = request.session.get('redemption_grant', {})
    if grant.get('expires', 0) > time.time():
        card = RedeemCard.objects.filter(pk=grant['card_id'], status='active', expires_at__gt=timezone.now()).first()
        if card:
            return {'card': service.card_json(card)}
    return {}

@endpoint(['POST'])
def verify(request, data):
    throttle('guest_verify_ip', ip(request), 30, 600)
    card = service.verify_card(data.get('code'))
    request.session.cycle_key()
    request.session['redemption_grant'] = {'card_id': str(card.pk), 'expires': time.time()+600}
    request.session.pop('redemption_receipt', None)
    return {'card': service.card_json(card)}

@sensitive_variables('data', 'bundle')
@endpoint(['POST'])
def preview(request, data):
    grant_card(request)
    throttle('guest_preview', ip(request), 30, 600)
    return {'account': service.session_summary(service.parse_session(data.get('session_json')))}

@sensitive_variables('data')
@endpoint(['POST'])
def submit(request, data):
    card_id = grant_card(request)
    throttle('guest_submit', ip(request), 15, 600)
    order = service.submit_session(card_id, data)
    request.session['redemption_receipt'] = str(order.pk)
    return {'order': service.order_json(order)}

@endpoint(['POST'])
def reset(request, data):
    request.session.pop('redemption_grant', None)
    request.session.pop('redemption_receipt', None)
    return {'ok': True}

@endpoint(['GET'], staff=True)
def dashboard(request, data):
    orders = RedemptionOrder.objects.select_related('card', 'assigned_to').order_by('-created_at')
    selected = request.GET.get('status', '')
    if selected in dict(RedemptionOrder.STATUS_CHOICES):
        orders = orders.filter(status=selected)
    recorded = Q(cost_cents__gt=0, receipt_length__gte=6)
    sums = (RedemptionOrder.objects.filter(status='succeeded')
            .annotate(receipt_length=Length('payment_reference'))
            .aggregate(sales=Sum('card__face_cents', filter=recorded, default=0),
                       costs=Sum('cost_cents', filter=recorded, default=0),
                       completed=Count('pk'), recorded=Count('pk', filter=recorded)))
    return {'orders': page_json(orders, request.GET.get('page', 1), lambda o: service.order_json(o, True)),
            'cards': page_json(RedeemCard.objects.order_by('-created_at'), request.GET.get('cards_page', 1), service.card_json),
            'agent_connected': service.active_agents(request.user).exists(),
            'stats': {'queued': RedemptionOrder.objects.filter(status='queued').count(),
                      'processing': RedemptionOrder.objects.filter(status='processing').count(),
                      'unused_cards': RedeemCard.objects.filter(status='active', expires_at__gt=timezone.now()).count(),
                      'sales_cents': sums['sales'], 'cost_cents': sums['costs'],
                      'profit_cents': sums['sales'] - sums['costs'],
                      'unrecorded': sums['completed'] - sums['recorded']}}

@endpoint(['GET', 'POST'], staff=True)
def generate(request, data):
    products = available_products().filter(platform='GPT', sale_cents__lte=settings.MAX_ORDER_CENTS)
    if request.method == 'GET':
        return {'items': list(products.values('id', 'name', 'sale_cents'))}
    throttle('card_generate', str(request.user.pk), 60, 600)
    product_id = service.request_uuid(data, 'product_id')
    expected_price = cents_field(data, 'sale_cents')
    with transaction.atomic():
        product = products.select_for_update().filter(pk=product_id).first()
        if not product or product.sale_cents != expected_price:
            raise Problem('商品或价格已变更，请重新打开生成卡密页面。', 409)
        card, raw = service.generate_card(request.user, {
            'plan': product.name, 'face_cents': product.sale_cents,
            'valid_days': data.get('valid_days', 30), 'request_key': data.get('request_key'),
        })
    return {'card': service.card_json(card), 'code': raw}

@endpoint(['POST'], staff=True)
def revoke(request, data, pk):
    service.revoke_card(request.user, pk)
    return {'ok': True}

def operator_order(order, actor):
    result = service.order_json(order, True)
    target = CHATGPT_PRODUCT_UPGRADES.get(order.card.plan)
    if target and order.status in service.OPEN_ORDER_STATUSES and order.assigned_to_id in (None, actor.pk):
        plan, url = target
        result['official_upgrade'] = {'plan': plan, 'url': url}
    return result


@endpoint(['GET'], staff=True)
def detail(request, data, pk):
    order = RedemptionOrder.objects.select_related('card', 'assigned_to').get(pk=pk)
    return {'order': operator_order(order, request.user), 'agent_connected': service.active_agents(request.user).exists()}

@endpoint(['GET'], staff=True)
def order_address(request, data, pk):
    RedemptionOrder.objects.only('pk').get(pk=pk)
    throttle('ops_address', str(request.user.pk), 30, 600)
    return {'address': fetch_ohio_address()}

@endpoint(['POST'], staff=True)
def transition(request, data, pk):
    order = service.change_order(request.user, pk, data)
    return {'order': operator_order(order, request.user)}

@endpoint(['POST'], staff=True)
def batch_close(request, data):
    throttle('order_batch_close', str(request.user.pk), 20, 60)
    return service.close_orders(request.user, data)

@endpoint(['POST'], staff=True)
def launch(request, data, pk):
    job = service.launch_order(request.user, pk, data)
    return {'launch_id': str(job.pk), 'status': 'pending'}

@endpoint(['POST'], staff=True)
def agent_register(request, data):
    throttle('agent_register', str(request.user.pk), 10, 600)
    BrowserAgent.objects.filter(operator=request.user, session_digest=digest(request.session.session_key)).delete()
    agent = BrowserAgent.objects.create(operator=request.user, session_digest=digest(request.session.session_key))
    return {'agent_id': str(agent.pk)}

@sensitive_variables('data')
@endpoint(['POST'], staff=True)
def agent_claim(request, data):
    throttle('agent_poll', str(request.user.pk), 300, 600)
    return {'job': service.claim_launch(request.user, request.session.session_key, data.get('agent_id'))}


@endpoint(['POST'], staff=True)
def agent_heartbeat(request, data):
    agent = service.agent_for_request(request.user, request.session.session_key, data.get('agent_id'))
    agent.save(update_fields=['last_seen_at'])
    return {'ok': True}

@endpoint(['POST'], staff=True)
def agent_report(request, data):
    service.report_launch(request.user, request.session.session_key, data)
    return {'ok': True}
