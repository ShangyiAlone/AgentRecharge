"""Guest card redemption. No platform request is made while parsing a Session."""
import ipaddress
import json
import re
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from . import card_vault, proxy_pool
from .models import BrowserAgent, BrowserLaunch, BrowserPairing, DailyExposure, RedeemCard, RedemptionOrder
from .security import Problem, cents_field, decrypt, digest, encrypt, text_field
from .services import audit, request_uuid

OPEN_ORDER_STATUSES = ('queued', 'processing')
MAX_BATCH_CLOSE = 200


def extract_json_object(raw):
    """Return the first balanced JSON object in raw, ignoring surrounding text."""
    start = raw.find('{')
    if start < 0:
        return None
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(raw)):
        char = raw[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == '{':
            depth += 1
        elif char == '}':
            depth -= 1
            if depth == 0:
                return raw[start:index + 1]
    return None


def parse_session(raw):
    if not isinstance(raw, str) or not 2 <= len(raw.encode('utf-8')) <= 131072:
        raise Problem('请粘贴完整 Session JSON，大小不得超过 128KB。')
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        # 客户粘贴的内容常夹带翻译插件等前后缀文本，尝试提取首个完整 JSON 对象。
        extracted = extract_json_object(raw) if isinstance(raw, str) else None
        try:
            data = json.loads(extracted) if extracted else None
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            raise Problem('Session JSON 无法解析，请确认复制了完整内容。')
    if not isinstance(data, dict):
        raise Problem('Session 必须是 JSON 对象。')
    user, account = data.get('user'), data.get('account')
    if not isinstance(user, dict) or not isinstance(account, dict):
        raise Problem('Session 缺少 user 或 account 对象。')
    email = user.get('email')
    if not isinstance(email, str) or len(email) > 254:
        raise Problem('Session 中没有有效的账户邮箱。')
    try:
        validate_email(email)
        account_id = str(uuid.UUID(str(account.get('id', ''))))
    except (ValidationError, ValueError, TypeError):
        raise Problem('Session 中的邮箱或 account.id 格式不正确。')
    access = data.get('accessToken')
    if not isinstance(access, str) or not re.fullmatch(r'[A-Za-z0-9._~+/%=\-]{40,16000}', access):
        raise Problem('Session 缺少有效格式的 accessToken。')
    expiry = data.get('expires')
    try:
        expiry = parse_datetime(expiry) if isinstance(expiry, str) else None
    except ValueError:
        expiry = None
    if not expiry or timezone.is_naive(expiry) or expiry <= timezone.now():
        raise Problem('Session 缺少有效到期时间，或已经过期。请重新获取。')
    cookie = data.get('sessionToken')
    if cookie is not None and (not isinstance(cookie, str) or not re.fullmatch(r'[A-Za-z0-9._~+/%=\-]{40,16000}', cookie)):
        raise Problem('sessionToken 格式不正确。不要用 accessToken 代替。')
    plan = account.get('planType', 'unknown')
    if not isinstance(plan, str) or not re.fullmatch(r'[A-Za-z0-9_\-]{1,40}', plan):
        plan = 'unknown'
    # accessToken 必须保留：履约时以客户身份调用官方 checkout 接口创建 Stripe 支付单。
    bundle = {'email': email, 'account_id': account_id, 'expires': expiry.isoformat(),
              'plan_type': plan, 'accessToken': access}
    # 「卖号工具」可能夹带的元数据（ip/ua/country/region/area）：仅管理员侧展示，不进入履约流程。
    regions = {}
    for field in ('country', 'region', 'area'):
        value = data.get(field)
        if isinstance(value, str):
            value = value.strip()
            if 1 <= len(value) <= 80 and value.isprintable():
                regions[field] = value
    address = data.get('ip')
    if isinstance(address, str):
        try:
            regions['ip'] = str(ipaddress.ip_address(address.strip()))
        except ValueError:
            pass
    agent = data.get('ua')
    if isinstance(agent, str):
        agent = agent.strip()
        if 1 <= len(agent) <= 200 and agent.isprintable():
            regions['ua'] = agent
    # 官方 Session 的 statsigContext 记录了获取该 Session 时的登录环境，比顶层夹带字段更可信，优先采用。
    context = data.get('statsigContext')
    if isinstance(context, dict):
        for field, key in (('country', 'country'), ('region', 'region'), ('area', 'regionCode')):
            value = context.get(key)
            if isinstance(value, str):
                value = value.strip()
                if 1 <= len(value) <= 80 and value.isprintable():
                    regions[field] = value
        address = context.get('ip')
        if isinstance(address, str):
            try:
                regions['ip'] = str(ipaddress.ip_address(address.strip()))
            except ValueError:
                pass
        agent = context.get('userAgent')
        if isinstance(agent, str):
            agent = agent.strip()
            if 1 <= len(agent) <= 200 and agent.isprintable():
                regions['ua'] = agent
    bundle['session_regions'] = regions
    if cookie:
        bundle['sessionToken'] = cookie
    return bundle


def session_summary(bundle):
    return {'email': bundle['email'], 'account_id': bundle['account_id'],
            'plan_type': bundle['plan_type'], 'expires': bundle['expires'],
            'login_mode': 'cookie' if bundle.get('sessionToken') else 'access_token',
            'identity_verified': False}


def card_json(card):
    return {'id': str(card.pk), 'plan': card.plan, 'face_cents': card.face_cents,
            'hint': card.hint, 'status': card.status, 'expires_at': card.expires_at.isoformat(),
            'created_at': card.created_at.isoformat(),
            'agent_id': str(card.agent_id) if card.agent_id else None,
            'agent_name': card.agent.name if card.agent_id else ''}


def public_card_json(card):
    """Guest-facing payload: never exposes the issuing agent or internal IDs."""
    result = card_json(card)
    result.pop('agent_id', None)
    result.pop('agent_name', None)
    return result


def order_json(order, operator=False):
    email = decrypt(order.email_encrypted)
    result = {'id': str(order.pk), 'plan': order.card.plan, 'status': order.status,
              'email': email if operator else email[:1] + '***@' + email.rsplit('@', 1)[1],
              'created_at': order.created_at.isoformat(), 'note': order.note}
    if operator:
        accounted = order.status == 'succeeded' and bool(order.cost_cents) and len(order.payment_reference or '') >= 6
        card = getattr(order, 'payment_card', None)
        result.update(face_cents=order.card.face_cents, version=order.version,
                      login_mode=order.login_mode, plan_type=order.plan_type,
                      session_regions=order.session_regions,
                      credential_available=bool(order.session_encrypted and order.credential_expires_at > timezone.now()),
                      credential_expires_at=order.credential_expires_at.isoformat(),
                      browser_status=order.browser_status, identity_verified=bool(order.browser_verified_at),
                      assigned_to=order.assigned_to.username if order.assigned_to else None,
                      cost_cents=order.cost_cents, payment_reference=order.payment_reference,
                      refund_reference=order.refund_reference,
                      proxy={'id': str(order.proxy_id), 'label': order.proxy.label, 'country': order.proxy.country,
                             'host': order.proxy.host, 'protocol': order.proxy.protocol}
                      if order.proxy_id else None,
                      proxy_assigned_at=order.proxy_assigned_at.isoformat() if order.proxy_assigned_at else None,
                      agent_id=str(order.agent_id) if order.agent_id else None,
                      agent_name=order.agent.name if order.agent_id else '',
                      payment_card=card_vault.card_json(card) if card else None,
                      profit_cents=order.card.face_cents - order.cost_cents if accounted else None)
    return result


@transaction.atomic
def generate_card(actor, data, agent=None):
    key = request_uuid(data)
    if RedeemCard.objects.filter(issue_key=key).exists():
        raise Problem('此生成请求已完成。明文只显示一次，丢失后请作废旧卡再生成。', 409)
    plan = text_field(data, 'plan', maximum=80)
    value = cents_field(data, 'face_cents')
    days = data.get('valid_days', 30)
    if type(days) is not int or not 1 <= days <= 365:
        raise Problem('有效期必须为 1–365 天。')
    raw = 'AR-' + secrets.token_hex(20).upper()
    card = RedeemCard.objects.create(issued_by=actor, agent=agent, issue_key=key,
                                   code_digest=digest(raw), hint=raw[-6:],
                                   plan=plan, face_cents=value,
                                   expires_at=timezone.now() + timedelta(days=days))
    audit(actor, 'card.generated', card, face_cents=value,
          agent=str(agent.pk) if agent else '')
    return card, raw


def verify_card(code):
    if not isinstance(code, str) or not re.fullmatch(r'AR-[0-9A-Fa-f]{40}', code.strip(), re.I):
        raise Problem('卡密无效、已使用或已过期。')
    card = RedeemCard.objects.filter(code_digest=digest(code.strip().upper()), status='active', expires_at__gt=timezone.now()).first()
    if not card:
        raise Problem('卡密无效、已使用或已过期。')
    return card


@transaction.atomic
def submit_session(card_id, data):
    if data.get('consent') is not True:
        raise Problem('请确认账户归属并同意将会话用于本次人工充值。')
    bundle = parse_session(data.get('session_json'))
    key = request_uuid(data)
    card = RedeemCard.objects.select_for_update().get(pk=card_id)
    prior = RedemptionOrder.objects.filter(card=card).first()
    identity = digest(bundle['email'] + ':' + bundle['account_id'])
    if prior:
        if prior.request_key == key and prior.identity_digest == identity:
            return prior
        raise Problem('卡密已提交，请查看当前页面的处理结果，不要重复提交。', 409)
    if RedemptionOrder.objects.filter(request_key=key).exists():
        raise Problem('请求标识冲突。', 409)
    if card.status != 'active' or card.expires_at <= timezone.now():
        raise Problem('卡密无效、已使用或已过期。')
    exposure, _ = DailyExposure.objects.get_or_create(day=timezone.localdate())
    if not DailyExposure.objects.filter(pk=exposure.pk,
            redeemed_cents__lte=settings.DAILY_REDEEM_LIMIT_CENTS-card.face_cents
            ).update(redeemed_cents=F('redeemed_cents') + card.face_cents):
        raise Problem('今日受理额度已满，请稍后或联系商家。', 409)
    if not RedeemCard.objects.filter(pk=card.pk, status='active').update(status='redeemed'):
        raise Problem('卡密已使用。', 409)
    expires = min(parse_datetime(bundle['expires']), timezone.now() + timedelta(hours=settings.REDEMPTION_SESSION_HOURS))
    session_regions = bundle.pop('session_regions')
    order = RedemptionOrder.objects.create(card=card, agent=card.agent, request_key=key,
        email_encrypted=encrypt(bundle['email']),
        identity_digest=identity, session_encrypted=encrypt(json.dumps(bundle)), credential_expires_at=expires,
        login_mode='cookie' if bundle.get('sessionToken') else 'access_token', plan_type=bundle['plan_type'],
        session_regions=session_regions)
    audit(None, 'guest.redeemed', order, card=str(card.pk))
    return order


@transaction.atomic
def revoke_card(actor, pk, agent=None):
    cards = RedeemCard.objects.select_for_update()
    if agent is not None:
        cards = cards.filter(agent=agent)
    card = cards.get(pk=pk)
    if card.status != 'active':
        raise Problem('只允许作废未使用卡密。', 409)
    card.status = 'revoked'
    card.save(update_fields=['status'])
    audit(actor, 'card.revoked', card)


@transaction.atomic
def change_order(actor, pk, data):
    order = RedemptionOrder.objects.select_for_update().select_related('card').get(pk=pk)
    if type(data.get('version')) is not int or data['version'] != order.version:
        raise Problem('订单已被更新，请刷新后重试。', 409)
    if order.assigned_to_id and order.assigned_to_id != actor.pk:
        raise Problem('此订单已由其他管理员接手。', 409)
    if data.get('confirmed') is not True:
        raise Problem('请核对真实处理情况后确认。')
    action, before = data.get('action'), order.status
    if action == 'start' and before == 'queued':
        order.status, order.assigned_to = 'processing', actor
    elif action == 'complete' and before == 'processing':
        order.cost_cents = cents_field(data, 'cost_cents', maximum=settings.MAX_ORDER_CENTS * 2)
        order.payment_reference = text_field(data, 'reference', 6)
        order.status = 'succeeded'
        order.session_encrypted = ''
        card = getattr(order, 'payment_card', None)
        if card is not None and card.status == 'reserved':
            card_vault.mark_used(actor, card.pk, {
                'confirmed': True, 'charged_cents': order.cost_cents,
                'reference': order.payment_reference})
        proxy_pool.release_proxy(order, outcome='ok')
    elif action == 'set_cost' and before == 'succeeded':
        order.cost_cents = cents_field(data, 'cost_cents', maximum=settings.MAX_ORDER_CENTS * 2)
        if len(order.payment_reference or '') < 6:
            order.payment_reference = text_field(data, 'reference', 6)
    elif action == 'close' and before in OPEN_ORDER_STATUSES:
        order.status, order.assigned_to = 'closed', actor
        order.session_encrypted = ''
        order.browser_status = 'closed'
        card = getattr(order, 'payment_card', None)
        if card is not None and card.status == 'reserved':
            card_vault.release_card(actor, card.pk, {'confirmed': True})
        proxy_pool.release_proxy(order, outcome='cancelled')
    elif action == 'refund' and before in ('queued', 'processing'):
        order.status = 'refund_pending'
        order.assigned_to = actor
        order.note = text_field(data, 'note', 3, 240)
        order.session_encrypted = ''
        card = getattr(order, 'payment_card', None)
        if card is not None and card.status == 'reserved':
            card_vault.release_card(actor, card.pk, {'confirmed': True})
        proxy_pool.release_proxy(order, outcome='cancelled')
    elif action == 'confirm_refund' and before == 'refund_pending':
        order.refund_reference = text_field(data, 'reference', 6)
        order.status = 'refunded'
        order.session_encrypted = ''
    else:
        raise Problem('不允许此状态变更。', 409)
    order.version += 1
    order.save()
    if action == 'close':
        BrowserLaunch.objects.filter(order=order, status__in=('pending', 'claimed')).update(status='cancelled')
    elif order.status in ('succeeded', 'refund_pending', 'refunded'):
        BrowserLaunch.objects.filter(order=order, status='pending').update(status='cancelled')
    audit(actor, 'redemption.' + str(action), order, before=before, after=order.status)
    return order


def close_orders(actor, data):
    entries = data.get('orders')
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_BATCH_CLOSE:
        raise Problem('请选择要关闭的订单，单次最多关闭 200 单。')
    if data.get('confirmed') is not True:
        raise Problem('请确认选中的订单尚未扣款。')

    versions = {}
    for entry in entries:
        if not isinstance(entry, dict) or type(entry.get('version')) is not int or entry['version'] < 0:
            raise Problem('订单标识或版本不正确。')
        try:
            pk = uuid.UUID(str(entry.get('id')))
        except (ValueError, TypeError):
            raise Problem('订单标识或版本不正确。') from None
        if pk in versions:
            raise Problem('同一订单只能选择一次。')
        versions[pk] = entry['version']

    results = []
    for pk, version in versions.items():
        result = {'id': str(pk), 'ok': False}
        try:
            change_order(actor, pk, {'action': 'close', 'version': version, 'confirmed': True})
            result['ok'] = True
        except RedemptionOrder.DoesNotExist:
            result['error'] = '订单不存在。'
        except Problem as error:
            result['error'] = error.message
        results.append(result)
    closed = sum(result['ok'] for result in results)
    return {'results': results, 'closed': closed, 'failed': len(results) - closed}


def active_agents(user):
    return BrowserAgent.objects.filter(operator=user, last_seen_at__gt=timezone.now() - timedelta(seconds=20))


@transaction.atomic
def launch_order(actor, pk, data):
    order = RedemptionOrder.objects.select_for_update().select_related('card').get(pk=pk)
    if type(data.get('version')) is not int or data['version'] != order.version:
        raise Problem('订单版本已变更，请刷新后重试。', 409)
    if order.status not in OPEN_ORDER_STATUSES:
        raise Problem('此订单已停止履约。', 409)
    if order.assigned_to_id and order.assigned_to_id != actor.pk:
        raise Problem('此订单已由其他管理员接手。', 409)
    if not order.session_encrypted or order.credential_expires_at <= timezone.now():
        raise Problem('登录资料已清理或过期，请联系用户重新确认。', 409)
    # 两种登录资料都可履约：有 Cookie 先恢复网页登录核对身份；只有 accessToken 直接走官方 checkout 建单。
    if not active_agents(actor).exists():
        raise Problem('浏览器助手未连接。请先在管理员电脑运行 scripts/fulfillment_browser.py。', 409)
    if BrowserLaunch.objects.filter(order=order, status__in=['pending', 'claimed'], expires_at__gt=timezone.now()).exists():
        raise Problem('此订单正在打开，请勿重复操作。', 409)
    if data.get('direct') is not True:
        proxy_pool.assign_proxy(actor, order, data.get('proxy_id'))
    if data.get('card_id'):
        try:
            card_id = uuid.UUID(str(data.get('card_id')))
        except (ValueError, TypeError):
            raise Problem('支付卡标识不正确。') from None
        card_vault.reserve_card(actor, card_id, {'order_id': str(order.pk)})
    launch = BrowserLaunch.objects.create(order=order, operator=actor, request_key=request_uuid(data),
                                          expires_at=timezone.now() + timedelta(seconds=60))
    order.status, order.assigned_to = 'processing', actor
    order.version += 1
    order.browser_status = 'pending'
    order.save()
    audit(actor, 'browser.requested', order, launch=str(launch.pk))
    return launch


PAIRING_TTL = 600
PAIRING_ALPHABET = '23456789'


def start_pairing():
    code = ''.join(secrets.choice(PAIRING_ALPHABET) for _ in range(6))
    return BrowserPairing.objects.create(code=code, expires_at=timezone.now() + timedelta(seconds=PAIRING_TTL))


def pending_pairings():
    now = timezone.now()
    return [{'pair_id': str(pairing.pk), 'code': pairing.code,
             'expires_in': max(0, int((pairing.expires_at - now).total_seconds()))}
            for pairing in BrowserPairing.objects.filter(operator__isnull=True, expires_at__gt=now).order_by('created_at')]


def approve_pairing(actor, pair_id):
    with transaction.atomic():
        try:
            pairing = BrowserPairing.objects.select_for_update().get(pk=uuid.UUID(str(pair_id)))
        except (ValueError, TypeError, BrowserPairing.DoesNotExist):
            raise Problem('配对请求无效。', 404)
        if pairing.operator_id or pairing.expires_at <= timezone.now():
            raise Problem('配对请求已失效，请让助手重新发起。', 409)
        token = secrets.token_urlsafe(32)
        agent = BrowserAgent.objects.create(operator=actor, token_hash=digest(token))
        pairing.operator, pairing.token_encrypted = actor, encrypt(token)
        pairing.approved_at = timezone.now()
        pairing.save(update_fields=['operator', 'token_encrypted', 'approved_at'])
    audit(actor, 'browser.paired', pairing, agent=str(agent.pk))
    return pairing


def pairing_status(pair_id):
    with transaction.atomic():
        try:
            pairing = BrowserPairing.objects.select_for_update().get(pk=uuid.UUID(str(pair_id)))
        except (ValueError, TypeError, BrowserPairing.DoesNotExist):
            raise Problem('配对请求无效。', 404)
        if pairing.expires_at <= timezone.now():
            raise Problem('配对已超时，请重新启动助手。', 410)
        if not pairing.operator_id:
            return {'status': 'pending'}
        if pairing.delivered_at or not pairing.token_encrypted:
            raise Problem('配对已完成，请重新启动助手。', 410)
        token = decrypt(pairing.token_encrypted)
        pairing.delivered_at = timezone.now()
        pairing.token_encrypted = ''
        pairing.save(update_fields=['delivered_at', 'token_encrypted'])
    agent = BrowserAgent.objects.get(token_hash=digest(token))
    audit(agent.operator, 'browser.pairing_delivered', pairing, agent=str(agent.pk))
    return {'status': 'approved', 'token': token, 'agent_id': str(agent.pk)}


def agent_for_token(token):
    agent = BrowserAgent.objects.select_related('operator').filter(token_hash=digest(token)).first()
    if agent is None or not agent.operator.is_active:
        raise Problem('浏览器助手未配对或配对已失效，请重新配对。', 401)
    return agent


def agent_for_request(agent, agent_id):
    if not isinstance(agent, BrowserAgent) or (agent_id and str(agent_id) != str(agent.pk)):
        raise Problem('浏览器助手会话无效，请重新配对。', 403)
    return agent


@transaction.atomic
def claim_launch(agent, agent_id):
    agent_for_request(agent, agent_id)
    user = agent.operator
    agent.save(update_fields=['last_seen_at'])
    # Lock the order first, matching operator transitions, then lock the launch job.
    pending = BrowserLaunch.objects.filter(operator=user, status='pending', expires_at__gt=timezone.now()).order_by('created_at').first()
    if not pending:
        return None
    order = RedemptionOrder.objects.select_for_update().select_related('card').get(pk=pending.order_id)
    job = BrowserLaunch.objects.select_for_update().get(pk=pending.pk)
    if job.status != 'pending' or job.expires_at <= timezone.now():
        return None
    if order.status != 'processing' or not order.session_encrypted or order.credential_expires_at <= timezone.now():
        job.status = 'cancelled'
        job.save(update_fields=['status'])
        return None
    bundle = json.loads(decrypt(order.session_encrypted))
    if not bundle.get('accessToken'):
        raise Problem('这份 Session 缺少 accessToken，无法创建官方支付单。', 409)
    job.status, job.agent = 'claimed', agent
    job.expires_at = timezone.now() + timedelta(seconds=180)
    job.save(update_fields=['status', 'agent', 'expires_at'])
    audit(user, 'browser.session_handoff', order, launch=str(job.pk))
    return {'id': str(job.pk), 'order_id': str(order.pk), 'email': bundle['email'],
            'account_id': bundle['account_id'], 'sessionToken': bundle.get('sessionToken', ''),
            'accessToken': bundle['accessToken'], 'expires': order.credential_expires_at.isoformat(),
            'proxy': proxy_pool.proxy_job(order.proxy)}


@transaction.atomic
def report_launch(agent, data):
    agent_for_request(agent, data.get('agent_id'))
    user = agent.operator
    lookup = BrowserLaunch.objects.get(pk=request_uuid(data, 'launch_id'), operator=user, agent=agent)
    order = RedemptionOrder.objects.select_for_update().get(pk=lookup.order_id)
    job = BrowserLaunch.objects.select_for_update().get(pk=lookup.pk)
    if job.status != 'claimed' or job.expires_at <= timezone.now() or order.status != 'processing':
        raise Problem('浏览器任务已失效。', 409)
    status = data.get('status')
    if status not in ('opened', 'failed', 'closed'):
        raise Problem('浏览器任务状态无效。')
    job.status = status
    job.save(update_fields=['status'])
    order.browser_status = status
    if status == 'opened':
        order.browser_verified_at = timezone.now()
    elif status in ('failed', 'closed'):
        proxy_pool.release_proxy(order, outcome=status)
    order.save(update_fields=['browser_status', 'browser_verified_at'])
    audit(user, 'browser.' + status, order, launch=str(job.pk))
