import json
import ipaddress
import logging
import re
import time
from functools import wraps

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ObjectDoesNotExist, RequestDataTooBig, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import F, Sum
from django.http import HttpResponse, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET

from . import services
from .models import Agent, AuditEvent, BrowserAgent, Order, Product, Purchase
from .platforms import SUPPORTED_PLATFORMS, normalize_platform
from .catalog_views import CATALOG_PLATFORMS
from .security import Problem, cents_field, decrypt, digest, password_field, text_field, throttle, verify_totp

logger = logging.getLogger(__name__)


def endpoint(methods, auth=False, staff=False, agent=False, reseller=False):
    def decorate(function):
        @wraps(function)
        def wrapped(request, *args, **kwargs):
            try:
                if request.method not in methods:
                    response = JsonResponse({'error': '不支持的请求方式。'}, status=405)
                    response['Allow'] = ', '.join(methods)
                    return response
                token = request.headers.get('X-Agent-Token', '')
                if agent and token:
                    # Paired assistant: the token replaces the web session and its MFA window.
                    request.agent = (BrowserAgent.objects.select_related('operator').filter(token_hash=digest(token)).first())
                    if request.agent is None:
                        raise Problem('浏览器助手未配对或配对已失效，请重新配对。', 401)
                    request.user = request.agent.operator
                    if not request.user.is_staff or not request.user.is_active:
                        raise Problem('没有运营权限。', 403)
                elif reseller:
                    if not request.user.is_authenticated or not request.user.is_active:
                        raise Problem('请先登录代理后台。', 401)
                    profile = Agent.objects.filter(user=request.user, status=Agent.Status.ACTIVE).first()
                    if profile is None:
                        raise Problem('代理账号未开通或已停用。', 403)
                    request.agent_profile = profile
                elif staff or auth:
                    if not request.user.is_authenticated:
                        raise Problem('请先登录。', 401)
                    if staff:
                        if not request.user.is_staff:
                            raise Problem('没有运营权限。', 403)
                        if time.time() - request.session.get('operator_mfa_at', 0) > settings.OPERATOR_SESSION_SECONDS:
                            raise Problem('运营验证已过期，请重新登录并输入动态验证码。', 401)
                elif agent:
                    raise Problem('浏览器助手未配对或配对已失效，请重新配对。', 401)
                data = {}
                if request.method == 'POST':
                    if request.content_type != 'application/json':
                        raise Problem('仅接受 application/json。', 415)
                    try:
                        data = json.loads(request.body)
                    except (ValueError, UnicodeDecodeError):
                        raise Problem('请求内容不是有效 JSON。')
                    if not isinstance(data, dict):
                        raise Problem('请求必须是 JSON 对象。')
                result = function(request, data, *args, **kwargs)
                if isinstance(result, HttpResponse):
                    return result
                return JsonResponse(result)
            except Problem as exc:
                response = JsonResponse({'error': exc.message}, status=exc.status)
                if exc.status == 429:
                    response['Retry-After'] = '600'
                return response
            except RequestDataTooBig:
                return JsonResponse({'error': '请求内容过大。'}, status=413)
            except ObjectDoesNotExist:
                return JsonResponse({'error': '记录不存在。'}, status=404)
            except ValidationError as exc:
                return JsonResponse({'error': '；'.join(exc.messages)}, status=400)
            except IntegrityError:
                return JsonResponse({'error': '记录已存在或发生重复操作，请刷新后检查。'}, status=409)
            except OperationalError:
                return JsonResponse({'error': '系统繁忙，请稍后重试；不要重复进行实际付款。'}, status=503)
        return wrapped
    return decorate


def client_address(request):
    # A trusted, isolated reverse proxy must overwrite X-Real-IP, never append it.
    peer = request.META.get('REMOTE_ADDR', '')
    try:
        address = canonical_ip(peer)
    except ValueError:
        return None
    if any(ipaddress.ip_address(address) in network for network in settings.TRUSTED_PROXY_NETWORKS):
        try:
            return canonical_ip(request.META.get('HTTP_X_REAL_IP', ''))
        except ValueError:
            pass
    return address


def canonical_ip(value):
    address = ipaddress.ip_address(value)
    if getattr(address, 'scope_id', None) is not None:
        raise ValueError('Scoped IP addresses are unsupported')
    return str(getattr(address, 'ipv4_mapped', None) or address)


def ip(request):
    return client_address(request) or 'unknown'


def user_json(user):
    return {'username': user.username, 'is_staff': user.is_staff} if user.is_authenticated else None


def product_json(product):
    return {'id': str(product.pk), 'name': product.name, 'platform': product.platform,
            'description': product.description, 'details': product.details, 'target_label': product.target_label,
            'target_help': product.target_help, 'sale_cents': product.sale_cents, 'usdt_cents': product.usdt_cents,
            'stock': product.stock, 'is_physical': product.is_physical, 'active': product.active}


def purchase_json(purchase, operator=False):
    result = {'id': str(purchase.pk), 'product_name': purchase.product_name, 'platform': purchase.platform,
              'sale_cents': purchase.sale_cents, 'status': purchase.status,
              'created_at': purchase.created_at.isoformat()}
    if operator:
        result.update(buyer=purchase.buyer.username, payment_reference=purchase.payment_reference)
    return result


def order_json(order, operator=False):
    purchase = order.voucher.purchase
    result = {'id': str(order.pk), 'product_name': purchase.product_name, 'platform': purchase.platform,
              'sale_cents': purchase.sale_cents, 'status': order.status, 'account': decrypt(order.account_encrypted),
              'note': order.note, 'created_at': order.created_at.isoformat(), 'version': order.version,
              'has_session': bool(order.session_encrypted)}
    if operator:
        result.update(buyer=order.buyer.username, cost_cents=order.cost_cents,
                      fulfillment_reference=order.fulfillment_reference, refund_reference=order.refund_reference,
                      session_exported_at=order.session_exported_at.isoformat() if order.session_exported_at else None)
    return result


def page_json(query, number, serializer, size=15):
    try:
        number = int(number)
    except (ValueError, TypeError):
        number = 1
    page = Paginator(query, size).get_page(number)
    return {'items': [serializer(item) for item in page], 'page': page.number,
            'pages': page.paginator.num_pages, 'total': page.paginator.count}


@require_GET
@ensure_csrf_cookie
def index(request):
    return render(request, 'index.html')


@require_GET
@ensure_csrf_cookie
def admin_page(request):
    # 管理员专用入口：不进入任何用户导航与站点地图，
    # 通过响应头与页面 meta 双重禁止搜索引擎收录。
    response = render(request, 'admin.html')
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    return response


def operator_page(view):
    """Gate an admin HTML page on a fresh operator login and mark it noindex."""
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        user = request.user
        mfa_at = request.session.get('operator_mfa_at', 0)
        if not (user.is_authenticated and user.is_active and user.is_staff
                and 0 <= time.time() - mfa_at <= settings.OPERATOR_SESSION_SECONDS):
            response = redirect('/admin')
        else:
            response = view(request, *args, **kwargs)
        response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
        return response
    return wrapped


@require_GET
def health(request):
    # Liveness only; never returns configuration or customer data.
    return JsonResponse({'status': 'ok'})


def csrf_failure(request, reason=''):
    return JsonResponse({'error': '安全校验失败，请刷新页面后重试。'}, status=403)


@ensure_csrf_cookie
@endpoint(['GET'])
def session(request, data):
    return {'user': user_json(request.user), 'csrf': get_token(request), 'support': settings.SUPPORT_CONTACT,
            'max_order_cents': settings.MAX_ORDER_CENTS, 'manual_fulfillment': True}


@endpoint(['POST'])
def register(request, data):
    throttle('register', ip(request), 5, 3600)
    username = text_field(data, 'username', 3, 32).lower()
    if not re.fullmatch(r'[a-z0-9_.-]{3,32}', username):
        raise Problem('用户名仅支持英文、数字、下划线、点和短横线。')
    password = password_field(data, 12)
    user = get_user_model()(username=username)
    validate_password(password, user=user)
    with transaction.atomic():
        user.set_password(password)
        user.save()
        services.audit(user, 'account.registered', user)
    login(request, user)
    return {'user': user_json(user), 'csrf': get_token(request)}


@endpoint(['POST'])
def sign_in(request, data):
    username = text_field(data, 'username', 3, 32).lower()
    password = password_field(data)
    throttle('login_ip', ip(request), 30, 600)
    throttle('login_account', username, 8, 600)
    user = authenticate(request, username=username, password=password)
    if not user or (user.is_staff and not verify_totp(user, data.get('totp', ''))):
        raise Problem('用户名、密码或动态验证码错误。', 401)
    # Clear any previous account's MFA state before logging in.
    request.session.flush()
    login(request, user)
    if user.is_staff:
        request.session['operator_mfa_at'] = time.time()
        request.session.set_expiry(settings.OPERATOR_SESSION_SECONDS)
    services.audit(user, 'account.login', user)
    return {'user': user_json(user), 'csrf': get_token(request)}


@endpoint(['POST'], auth=True)
def sign_out(request, data):
    logout(request)
    return {'ok': True, 'csrf': get_token(request)}


@endpoint(['GET'])
def catalog(request, data):
    return {'items': [product_json(p) for p in Product.objects.filter(active=True, platform__in=SUPPORTED_PLATFORMS).order_by('sale_cents')]}


@endpoint(['GET', 'POST'], auth=True)
def purchases(request, data):
    if request.method == 'POST':
        throttle('purchase', str(request.user.pk), 15, 600)
        return {'purchase': purchase_json(services.create_purchase(request.user, data))}
    query = Purchase.objects.filter(buyer=request.user).order_by('-created_at')
    return page_json(query, request.GET.get('page', 1), purchase_json)


@endpoint(['GET'], auth=True)
def orders(request, data):
    query = Order.objects.filter(buyer=request.user).select_related('voucher__purchase').order_by('-created_at')
    result = page_json(query, request.GET.get('page', 1), order_json)
    result['stats'] = {'total': query.count(), 'pending': query.filter(status__in=['queued', 'processing']).count(),
                       'completed': query.filter(status='succeeded').count()}
    return result


@endpoint(['POST'], auth=True)
def redeem(request, data):
    throttle('redeem_user', str(request.user.pk), 10, 600)
    throttle('redeem_ip', ip(request), 40, 600)
    return {'order': order_json(services.redeem_voucher(request.user, data))}


@endpoint(['GET'], staff=True)
def ops_dashboard(request, data):
    order_query = Order.objects.select_related('voucher__purchase', 'buyer').order_by('-created_at')
    purchase_query = Purchase.objects.select_related('buyer').order_by('-created_at')
    order_status = request.GET.get('order_status', '')
    purchase_status = request.GET.get('purchase_status', '')
    if order_status in Order.State.values:
        order_query = order_query.filter(status=order_status)
    if purchase_status in Purchase.State.values:
        purchase_query = purchase_query.filter(status=purchase_status)
    completed = Order.objects.filter(status=Order.State.SUCCEEDED)
    totals = completed.aggregate(sales=Sum('voucher__purchase__sale_cents'), cost=Sum('cost_cents'))
    return {
        'stats': {'queued': Order.objects.filter(status='queued').count(),
                  'processing': Order.objects.filter(status='processing').count(),
                  'unpaid': Purchase.objects.filter(status='unpaid').count(),
                  'refund_pending': Order.objects.filter(status='refund_pending').count(),
                  'completed_sales_cents': totals['sales'] or 0, 'cost_cents': totals['cost'] or 0,
                  'profit_cents': (totals['sales'] or 0) - (totals['cost'] or 0)},
        'purchases': page_json(purchase_query, request.GET.get('purchases_page', 1), lambda p: purchase_json(p, True)),
        'orders': page_json(order_query, request.GET.get('orders_page', 1), lambda o: order_json(o, True)),
        'products': [product_json(p) for p in Product.objects.filter(platform__in=SUPPORTED_PLATFORMS).order_by('created_at')],
        'audit': [{'actor': e.actor.username if e.actor else 'system', 'action': e.action,
                   'object_id': e.object_id, 'created_at': e.created_at.isoformat()}
                  for e in AuditEvent.objects.select_related('actor').order_by('-id')[:20]],
    }


@endpoint(['GET', 'POST'], staff=True)
def ops_products(request, data):
    if request.method == 'GET':
        products = Product.objects.filter(platform__in=CATALOG_PLATFORMS).order_by('-created_at', 'pk')
        return {'items': [product_json(product) for product in products]}
    throttle('ops_write', str(request.user.pk), 60, 600)
    if data.get('action') == 'delete':
        product_id = services.request_uuid(data, 'id')
        with transaction.atomic():
            product = Product.objects.select_for_update().filter(
                pk=product_id, platform__in=CATALOG_PLATFORMS).first()
            if product is None:
                raise Problem('商品不存在。', 404)
            if product.purchase_set.exists() or product.usdtcheckout_set.exists():
                raise Problem('该商品已有订单或付款记录，不能删除；请改为「未上架」。', 409)
            services.audit(request.user, 'product.deleted', product,
                           name=product.name, platform=product.platform)
            product.delete()
        return {'deleted': True, 'id': str(product_id)}
    fields = {key: text_field(data, key, maximum=maximum) for key, maximum in
              [('name', 80), ('platform', 40), ('description', 240), ('target_label', 40), ('target_help', 200)]}
    # Catalog-only services can be quoted manually without changing fulfillment platforms.
    if fields['platform'] not in CATALOG_PLATFORMS:
        fields['platform'] = normalize_platform(fields['platform'])
    if type(data.get('active')) is not bool:
        raise Problem('请明确设置上架状态。')
    fields['active'] = data['active']
    physical = fields['platform'] in Product.PHYSICAL_PLATFORMS
    fields['sale_cents'] = None if physical or data.get('sale_cents') is None and not fields['active'] else cents_field(data, 'sale_cents')
    if 'usdt_cents' in data:
        fields['usdt_cents'] = None if data['usdt_cents'] is None else cents_field(data, 'usdt_cents')
        if fields['usdt_cents'] and fields['platform'] not in ('GPT', *Product.PHYSICAL_PLATFORMS):
            raise Problem('USDT 支付仅支持 GPT 与实物商品。')
    elif fields['platform'] not in ('GPT', *Product.PHYSICAL_PLATFORMS):
        fields['usdt_cents'] = None
    if 'stock' in data:
        stock = data['stock']
        if fields['platform'] in Product.PHYSICAL_PLATFORMS:
            if type(stock) is not int or not 0 <= stock <= 1_000_000:
                raise Problem('实物库存需为 0 至 1000000 的整数。')
            fields['stock'] = stock
        else:
            fields['stock'] = None
    if 'details' in data:
        details = data['details']
        if not isinstance(details, str) or len(details) > 4000:
            raise Problem('商品详情最多 4000 字。')
        details = details.replace('\r\n', '\n').replace('\r', '\n').strip()
        if any(ord(char) < 32 and char not in '\n\t' or ord(char) == 127 for char in details):
            raise Problem('输入包含不允许的控制字符。')
        fields['details'] = details
    with transaction.atomic():
        if data.get('id'):
            product = Product.objects.select_for_update().get(pk=services.request_uuid(data, 'id'))
            if product.platform != fields['platform'] and product.usdtcheckout_set.exists():
                raise Problem('已有付款订单的商品不能更改商品类型。')
            if fields['platform'] in Product.PHYSICAL_PLATFORMS and fields.get('stock', product.stock) is None:
                raise Problem('请设置实物库存。')
            if physical and fields['active'] and not fields.get('usdt_cents', product.usdt_cents):
                raise Problem('实物商品上架前需设置 USDT 售价。')
            for key, value in fields.items():
                setattr(product, key, value)
            product.save()
        else:
            if physical and fields['active'] and not fields.get('usdt_cents'):
                raise Problem('实物商品上架前需设置 USDT 售价。')
            if fields['platform'] in Product.PHYSICAL_PLATFORMS and fields.get('stock') is None:
                raise Problem('请设置实物库存。')
            if Product.objects.count() >= 100:
                raise Problem('最多配置 100 个商品。')
            product = Product.objects.create(**fields)
        services.audit(request.user, 'product.saved', product, active=product.active, sale_cents=product.sale_cents)
    return {'product': product_json(product)}


@endpoint(['POST'], staff=True)
def ops_issue(request, data, pk):
    throttle('ops_write', str(request.user.pk), 60, 600)
    return {'code': services.issue_voucher(request.user, pk, data),
            'notice': '卡密仅显示本次。请通过私密渠道交付给绑定购买者，有效期 30 天。'}


@endpoint(['POST'], staff=True)
def ops_close(request, data, pk):
    throttle('ops_write', str(request.user.pk), 60, 600)
    services.close_purchase(request.user, pk, data)
    return {'ok': True}


@endpoint(['POST'], staff=True)
def ops_reissue(request, data, pk):
    throttle('ops_write', str(request.user.pk), 60, 600)
    return {'code': services.reissue_voucher(request.user, pk, data)}


@endpoint(['POST'], staff=True)
def ops_transition(request, data, pk):
    throttle('ops_write', str(request.user.pk), 60, 600)
    return {'order': order_json(services.transition_order(request.user, pk, data), True)}


# 会话 Cookie 的下发模板：管理员将导出文件交给 open_session.py 注入受控浏览器。
SESSION_COOKIES = {
    'GPT': {'name': '__Secure-next-auth.session-token', 'domain': '.chatgpt.com'},
    'Claude': {'name': 'sessionKey', 'domain': '.claude.ai'},
}


@endpoint(['GET'], staff=True)
def ops_order_session(request, data, pk):
    throttle('ops_session', str(request.user.pk), 30, 600)
    try:
        order = Order.objects.select_related('voucher__purchase').get(pk=pk)
    except Order.DoesNotExist:
        raise Problem('订单不存在。', 404)
    if not order.session_encrypted:
        raise Problem('该订单没有可用的会话凭证（可能已完成擦除）。', 404)
    platform = order.voucher.purchase.platform
    cookie = SESSION_COOKIES[platform]
    payload = {'platform': platform, 'order_id': str(order.pk), 'account': decrypt(order.account_encrypted),
               'exported_at': timezone.now().isoformat(),
               'cookies': [{'name': cookie['name'], 'value': decrypt(order.session_encrypted),
                            'domain': cookie['domain'], 'path': '/', 'secure': True, 'httpOnly': True,
                            'sameSite': 'Lax'}]}
    order.session_exported_at = timezone.now()
    order.save(update_fields=['session_exported_at', 'updated_at'])
    services.audit(request.user, 'order.session_exported', order)
    response = JsonResponse(payload)
    response['Content-Disposition'] = f'attachment; filename="session-{str(order.pk)[:8]}.json"'
    return response
