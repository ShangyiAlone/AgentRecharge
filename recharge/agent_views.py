"""下游经销商（代理）后台。

代理通过一次性邀请码开通独立账号，只能看到自己的支付卡、卡密和充值订单。
支付卡与卡密在数据库层用 ``agent`` 字段隔离；主站订单只能使用 agent 为空
的卡池，代理订单只能使用同一代理的卡池。
"""
import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.password_validation import validate_password
from django.db import transaction
from django.db.models import Count, Sum
from django.middleware.csrf import get_token
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET

from . import card_vault, redemption as service
from .catalog_views import available_products
from .models import Agent, AgentInvite, PaymentCard, RedeemCard, RedemptionOrder
from .security import Problem, decrypt, digest, password_field, text_field, throttle
from .views import endpoint, ip, operator_page

USERNAME_RE = re.compile(r'[a-z0-9_.-]{3,32}')


def _agent_json(agent):
    return {
        'id': str(agent.pk), 'name': agent.name, 'contact': agent.contact,
        'username': agent.user.username, 'status': agent.status,
        'created_at': agent.created_at.isoformat(),
    }


def _current_agent(request):
    return Agent.objects.select_related('user').filter(
        user=request.user, status=Agent.Status.ACTIVE).first()


def _invite(token):
    if not isinstance(token, str) or not 20 <= len(token) <= 120:
        return None
    return AgentInvite.objects.filter(
        token_digest=digest(token), used_at__isnull=True,
        expires_at__gt=timezone.now()).select_related('created_by').first()


def _agent_order_json(order):
    email = decrypt(order.email_encrypted)
    return {
        'id': str(order.pk), 'plan': order.card.plan, 'face_cents': order.card.face_cents,
        'status': order.status, 'email_masked': card_vault.mask_email(email),
        'created_at': order.created_at.isoformat(), 'note': order.note,
    }


@require_GET
@ensure_csrf_cookie
def portal(request):
    response = render(request, 'agent.html')
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    return response


@require_GET
@ensure_csrf_cookie
def join_page(request, token):
    invite = _invite(token)
    response = render(request, 'agent_join.html', {
        'token': token, 'valid': invite is not None,
        'label': invite.label if invite else '',
    })
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    return response


@ensure_csrf_cookie
@endpoint(['GET'])
def session(request, data):
    agent = _current_agent(request) if request.user.is_authenticated else None
    return {'csrf': get_token(request), 'support': settings.SUPPORT_CONTACT,
            'agent': _agent_json(agent) if agent else None}


@sensitive_variables('data', 'password')
@endpoint(['POST'])
def login_view(request, data):
    username = text_field(data, 'username', 3, 32).lower()
    password = password_field(data)
    throttle('agent_login_ip', ip(request), 30, 600)
    throttle('agent_login_user', username, 8, 600)
    user = authenticate(request, username=username, password=password)
    agent = (Agent.objects.select_related('user')
             .filter(user=user, status=Agent.Status.ACTIVE).first()) if user else None
    if agent is None or not user.is_active:
        raise Problem('代理账号或密码错误，或账号已停用。', 401)
    request.session.flush()
    login(request, user)
    request.session.set_expiry(8 * 3600)
    service.audit(user, 'agent.login', user)
    return {'agent': _agent_json(agent), 'csrf': get_token(request)}


@endpoint(['POST'])
def logout_view(request, data):
    # 停用或权限变化后也必须能清除会话。
    logout(request)
    return {'ok': True, 'csrf': get_token(request)}


@sensitive_variables('data', 'password')
@endpoint(['POST'])
def join(request, data):
    token = data.get('token')
    username = text_field(data, 'username', 3, 32).lower()
    if not USERNAME_RE.fullmatch(username):
        raise Problem('用户名仅支持英文、数字、下划线、点和短横线。')
    password = password_field(data, 12)
    name = text_field(data, 'name', 1, 60)
    contact = text_field(data, 'contact', 0, 120) if data.get('contact') else ''
    throttle('agent_join_ip', ip(request), 10, 3600)
    invite = _invite(token)
    if invite is None:
        raise Problem('邀请码无效、已使用或已过期。', 404)
    user_model = get_user_model()
    candidate = user_model(username=username)
    validate_password(password, user=candidate)
    with transaction.atomic():
        invite = AgentInvite.objects.select_for_update().filter(pk=invite.pk).first()
        if invite is None or invite.used_at or invite.expires_at <= timezone.now():
            raise Problem('邀请码无效、已使用或已过期。', 404)
        if user_model.objects.filter(username=username).exists():
            raise Problem('这个用户名已被占用。', 409)
        candidate.set_password(password)
        candidate.is_staff = False
        candidate.save()
        agent = Agent.objects.create(user=candidate, name=name, contact=contact,
                                     created_by=invite.created_by)
        invite.used_at = timezone.now()
        invite.used_by = agent
        invite.save(update_fields=['used_at', 'used_by'])
    request.session.flush()
    login(request, candidate)
    request.session.set_expiry(8 * 3600)
    service.audit(candidate, 'agent.joined', agent, invite=str(invite.pk))
    return {'agent': _agent_json(agent), 'csrf': get_token(request)}


@endpoint(['GET', 'POST'], reseller=True)
def cards(request, data):
    agent = request.agent_profile
    if request.method == 'GET':
        cards = PaymentCard.objects.filter(agent=agent).order_by('status', '-created_at')
        return {
            'items': [card_vault.card_json(card) for card in cards[:500]],
            'stats': {
                'total': cards.count(),
                'available': cards.filter(status=PaymentCard.State.AVAILABLE).count(),
                'reserved': cards.filter(status=PaymentCard.State.RESERVED).count(),
                'used': cards.filter(status=PaymentCard.State.USED).count(),
                'disabled': cards.filter(status=PaymentCard.State.DISABLED).count(),
            },
        }
    return {'card': card_vault.card_json(
        card_vault.create_card(request.user, data, agent=agent))}


@endpoint(['POST'], reseller=True)
def card(request, data, pk):
    return {'card': card_vault.card_json(
        card_vault.update_card(request.user, pk, data, agent=request.agent_profile))}


@endpoint(['POST'], reseller=True)
def card_reveal(request, data, pk):
    return {'card': card_vault.reveal_card(request.user, pk, agent=request.agent_profile)}


@endpoint(['POST'], reseller=True)
def card_status(request, data, pk):
    action = data.get('action')
    if action not in ('disable', 'enable'):
        raise Problem('未知的支付卡操作。')
    return {'card': card_vault.card_json(card_vault.set_active(
        request.user, pk, action == 'enable', agent=request.agent_profile))}


@endpoint(['GET', 'POST'], reseller=True)
def redeem_cards(request, data):
    agent = request.agent_profile
    if request.method == 'GET':
        cards = RedeemCard.objects.filter(agent=agent).order_by('-created_at')
        products = available_products().filter(
            platform='GPT', sale_cents__lte=settings.MAX_ORDER_CENTS)
        return {
            'items': [service.card_json(card) for card in cards[:500]],
            'products': list(products.values('id', 'name', 'sale_cents')),
            'stats': {
                'total': cards.count(),
                'unused': cards.filter(status='active', expires_at__gt=timezone.now()).count(),
                'used': cards.filter(status='redeemed').count(),
                'revoked': cards.filter(status='revoked').count(),
            },
        }
    throttle('agent_card_generate', str(request.user.pk), 60, 600)
    card, raw = service.generate_card(request.user, data, agent=agent)
    return {'card': service.card_json(card), 'code': raw}


@endpoint(['POST'], reseller=True)
def redeem_card_revoke(request, data, pk):
    service.revoke_card(request.user, pk, agent=request.agent_profile)
    return {'ok': True}


@endpoint(['GET'], reseller=True)
def orders(request, data):
    agent = request.agent_profile
    entries = (RedemptionOrder.objects.filter(agent=agent)
               .select_related('card').order_by('-created_at'))
    succeeded = entries.filter(status='succeeded')
    sales = succeeded.aggregate(total=Sum('card__face_cents'))['total'] or 0
    return {
        'items': [_agent_order_json(order) for order in entries[:200]],
        'stats': {
            'total': entries.count(),
            'queued': entries.filter(status__in=('queued', 'processing')).count(),
            'succeeded': succeeded.count(),
            'sales_cents': sales,
        },
    }


# ---- 运营后台：代理账号与邀请码 ----

@require_GET
@ensure_csrf_cookie
@operator_page
def admin_page(request):
    response = render(request, 'agents_admin.html', {'admin_section': 'agents'})
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    return response


@endpoint(['GET'], staff=True)
def agent_list(request, data):
    agents = (Agent.objects.select_related('user')
              .annotate(card_count=Count('payment_cards', distinct=True),
                        redeem_count=Count('redeem_cards', distinct=True),
                        order_count=Count('orders', distinct=True))
              .order_by('status', '-created_at'))
    sales = dict(RedemptionOrder.objects.filter(agent__isnull=False, status='succeeded')
                 .values_list('agent_id').annotate(total=Sum('card__face_cents')))
    unused = dict(RedeemCard.objects.filter(agent__isnull=False, status='active',
                                            expires_at__gt=timezone.now())
                  .values_list('agent_id').annotate(total=Count('pk')))
    now = timezone.now()
    return {
        'items': [{
            **_agent_json(agent), 'payment_cards': agent.card_count,
            'redeem_cards': agent.redeem_count, 'orders': agent.order_count,
            'unused_cards': unused.get(agent.pk, 0),
            'sales_cents': sales.get(agent.pk, 0),
        } for agent in agents[:500]],
        'stats': {
            'total': Agent.objects.count(),
            'active': Agent.objects.filter(status=Agent.Status.ACTIVE).count(),
            'suspended': Agent.objects.filter(status=Agent.Status.SUSPENDED).count(),
            'invites': AgentInvite.objects.filter(used_at__isnull=True,
                                                  expires_at__gt=now).count(),
        },
    }


@endpoint(['GET', 'POST'], staff=True)
def invites(request, data):
    now = timezone.now()
    if request.method == 'GET':
        entries = (AgentInvite.objects.filter(used_at__isnull=True)
                   .select_related('created_by').order_by('-created_at')[:100])
        return {'items': [{
            'id': str(invite.pk), 'label': invite.label,
            'created_at': invite.created_at.isoformat(),
            'expires_at': invite.expires_at.isoformat(),
            'expired': invite.expires_at <= now,
            'created_by': invite.created_by.username,
        } for invite in entries]}
    label = text_field(data, 'label', 0, 60) if data.get('label') else ''
    days = data.get('valid_days', settings.AGENT_INVITE_DAYS)
    if type(days) is not int or not 1 <= days <= 90:
        raise Problem('邀请码有效期必须为 1–90 天。')
    token = secrets.token_urlsafe(24)
    invite = AgentInvite.objects.create(
        token_digest=digest(token), label=label, created_by=request.user,
        expires_at=now + timedelta(days=days))
    service.audit(request.user, 'agent.invite_created', invite, label=label, days=days)
    return {'invite': {'id': str(invite.pk), 'code': token,
                       'path': f'/agent/join/{token}',
                       'expires_at': invite.expires_at.isoformat()}}


@endpoint(['POST'], staff=True)
def agent_status(request, data, pk):
    action = data.get('action')
    if action not in ('suspend', 'activate'):
        raise Problem('未知的代理操作。')
    with transaction.atomic():
        agent = Agent.objects.select_for_update().select_related('user').get(pk=pk)
        agent.status = (Agent.Status.ACTIVE if action == 'activate'
                        else Agent.Status.SUSPENDED)
        agent.save(update_fields=['status', 'updated_at'])
    service.audit(request.user, f'agent.{action}', agent, name=agent.name)
    return {'agent': _agent_json(agent)}
