import re
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import AuditEvent, DailyExposure, Order, Product, Purchase, Voucher
from .platforms import SUPPORTED_PLATFORMS, normalize_platform
from .security import Problem, cents_field, digest, encrypt, text_field

# 用户会话凭证的平台格式约束：只做格式校验与加密存储，
# 真正的身份解析由管理员在受控浏览器内完成（服务器直连平台接口会被风控）。
SESSION_RULES = {
    'GPT': (r'[A-Za-z0-9._-]{80,4096}', '请填写 chatgpt.com 的 __Secure-next-auth.session-token Cookie 值。'),
    'Claude': (r'sk-ant-sid01-[A-Za-z0-9_%\-]{50,512}', '请填写 claude.ai 的 sessionKey Cookie 值（以 sk-ant-sid01- 开头）。'),
}


def validate_session(platform, value):
    rule = SESSION_RULES.get(platform)
    if not rule or not re.fullmatch(rule[0], value):
        raise Problem('会话凭证格式不正确。' + (rule[1] if rule else '该平台暂不支持会话代充。'))
    return value


def audit(actor, action, obj, **metadata):
    AuditEvent.objects.create(actor=actor, action=action, object_id=str(obj.pk), metadata=metadata)


def request_uuid(data, key='request_key'):
    try:
        return uuid.UUID(str(data.get(key, '')))
    except (ValueError, TypeError, AttributeError):
        raise Problem('请求标识无效，请刷新后重试。')


@transaction.atomic
def create_purchase(user, data):
    key = request_uuid(data)
    prior = Purchase.objects.filter(request_key=key).first()
    product_id = request_uuid(data, 'product_id')
    if prior:
        if prior.buyer_id != user.id or prior.product_id != product_id:
            raise Problem('请求标识冲突。', 409)
        return prior
    # Lock buyer so concurrent requests cannot bypass the outstanding-purchase cap.
    get_user_model().objects.select_for_update().get(pk=user.pk)
    if Purchase.objects.filter(buyer=user, status=Purchase.State.UNPAID).count() >= 5:
        raise Problem('最多保留 5 笔待付款申请，请先联系商家处理。')
    try:
        product = Product.objects.select_for_update().get(pk=product_id, active=True, platform__in=SUPPORTED_PLATFORMS)
    except Product.DoesNotExist:
        raise Problem('商品不存在或已下架。', 404)
    if product.sale_cents is None or product.sale_cents > settings.MAX_ORDER_CENTS:
        raise Problem('商品超过当前单笔限额。')
    item = Purchase.objects.create(buyer=user, product=product, product_name=product.name,
                                   platform=product.platform, sale_cents=product.sale_cents, request_key=key)
    audit(user, 'purchase.created', item, sale_cents=item.sale_cents)
    return item


@transaction.atomic
def issue_voucher(actor, pk, data):
    purchase = Purchase.objects.select_for_update().get(pk=pk)
    if purchase.status != Purchase.State.UNPAID:
        raise Problem('该申请已处理，不能重复发卡。', 409)
    reference = text_field(data, 'payment_reference', 6)
    if data.get('received_cents') != purchase.sale_cents or type(data.get('received_cents')) is not int:
        raise Problem('确认到账金额与订单不符。')
    if data.get('confirmed') is not True:
        raise Problem('请先在收款渠道核实到账。')
    raw = 'AR-' + secrets.token_hex(20).upper()  # 160-bit entropy, never stored in plaintext.
    voucher = Voucher.objects.create(purchase=purchase, digest=digest(raw), hint=raw[-6:],
                                      expires_at=timezone.now() + timedelta(days=30))
    purchase.status = Purchase.State.ISSUED
    purchase.payment_reference = reference
    purchase.save(update_fields=['status', 'payment_reference'])
    audit(actor, 'voucher.issued', voucher, purchase=str(pk), sale_cents=purchase.sale_cents)
    return raw


@transaction.atomic
def redeem_voucher(user, data):
    key = request_uuid(data)
    platform = normalize_platform(data['platform']) if 'platform' in data else None
    raw = text_field(data, 'code', 10, 64).upper().replace(' ', '')
    account = text_field(data, 'account', 3, 128)
    if not re.fullmatch(r'[A-Za-z0-9@._+\-]{3,128}', account):
        raise Problem('仅支持公开账号 ID 或邮箱格式，不接受链接、密码或会话凭证。')
    if data.get('acknowledged') is not True:
        raise Problem('请确认账户归属与人工履约说明。')
    prior = Order.objects.filter(request_key=key).select_related('voucher').first()
    if prior:
        if prior.buyer_id != user.id or prior.account_digest != digest(account) or prior.voucher.digest != digest(raw):
            raise Problem('请求标识冲突。', 409)
        if platform and normalize_platform(prior.voucher.purchase.platform) != platform:
            raise Problem('所选平台与卡密不符，请选择对应的 GPT 或 Claude 服务。')
        return prior
    try:
        lookup = Voucher.objects.only('purchase_id').get(digest=digest(raw))
    except Voucher.DoesNotExist:
        raise Problem('卡密不可用、已过期或不属于当前账号。')
    # One lock order across issue/refund/reissue/redeem prevents lock-order deadlocks.
    purchase = Purchase.objects.select_for_update().get(pk=lookup.purchase_id)
    voucher = Voucher.objects.select_for_update().get(purchase=purchase)
    voucher.purchase = purchase
    if platform and normalize_platform(purchase.platform) != platform:
        raise Problem('所选平台与卡密不符，请选择对应的 GPT 或 Claude 服务。')
    # The code may have been rotated while waiting for the purchase lock.
    if voucher.digest != digest(raw):
        raise Problem('卡密不可用、已过期或不属于当前账号。')
    prior = Order.objects.filter(request_key=key).select_related('voucher').first()
    if prior:
        if prior.buyer_id == user.id and prior.account_digest == digest(account) and prior.voucher.digest == digest(raw):
            return prior
        raise Problem('请求标识冲突。', 409)
    if (voucher.purchase.buyer_id != user.id or voucher.status != Voucher.State.ACTIVE
            or voucher.expires_at <= timezone.now() or voucher.purchase.status != Purchase.State.ISSUED):
        raise Problem('卡密不可用、已过期或不属于当前账号。')
    session = data.get('session')
    if session:
        if data.get('session_consent') is not True:
            raise Problem('请先勾选同意提供登录会话，才能提交会话代充。')
        if not isinstance(session, str):
            raise Problem('会话凭证格式不正确。' + SESSION_RULES[purchase.platform][1])
        session = validate_session(purchase.platform, session.strip())
    exposure, _ = DailyExposure.objects.get_or_create(day=timezone.localdate())
    if not DailyExposure.objects.filter(pk=exposure.pk,
            redeemed_cents__lte=settings.DAILY_REDEEM_LIMIT_CENTS - voucher.purchase.sale_cents
            ).update(redeemed_cents=F('redeemed_cents') + voucher.purchase.sale_cents):
        raise Problem('今日受理额度已满，请联系商家或明日重试。', 409)
    if not Voucher.objects.filter(pk=voucher.pk, status=Voucher.State.ACTIVE).update(status=Voucher.State.REDEEMED):
        raise Problem('卡密已使用。', 409)
    order = Order.objects.create(voucher=voucher, buyer=user, account_encrypted=encrypt(account),
                                 account_digest=digest(account), request_key=key,
                                 session_encrypted=encrypt(session) if session else '')
    audit(user, 'voucher.redeemed', order, voucher=str(voucher.pk))
    return order


@transaction.atomic
def transition_order(actor, pk, data):
    order = Order.objects.select_for_update(of=('self',)).select_related('voucher__purchase').get(pk=pk)
    if type(data.get('version')) is not int or data['version'] != order.version:
        raise Problem('订单已被其他操作更新，请刷新后重试。', 409)
    action = data.get('action')
    before = order.status
    if data.get('confirmed') is not True:
        raise Problem('请核对实际履约或退款情况后确认。')
    if action == 'start' and before == Order.State.QUEUED:
        order.status = Order.State.PROCESSING
    elif action == 'complete' and before == Order.State.PROCESSING:
        order.cost_cents = cents_field(data, 'cost_cents', maximum=settings.MAX_ORDER_CENTS * 2)
        order.fulfillment_reference = text_field(data, 'reference', 6)
        if data.get('confirmed') is not True:
            raise Problem('请确认已在平台核实充值成功。')
        order.status = Order.State.SUCCEEDED
        # 会话凭证只在履约期间有效：完成即擦除，不留存用户登录态。
        order.session_encrypted = ''
    elif action == 'refund' and before in (Order.State.QUEUED, Order.State.PROCESSING):
        order.note = text_field(data, 'note', 3, 240)
        order.status = Order.State.REFUND_PENDING
    elif action == 'confirm_refund' and before == Order.State.REFUND_PENDING:
        order.refund_reference = text_field(data, 'reference', 6)
        if data.get('confirmed') is not True:
            raise Problem('请确认已实际退回款项。')
        order.status = Order.State.REFUNDED
        order.session_encrypted = ''
        purchase = order.voucher.purchase
        purchase.status = Purchase.State.REFUNDED
        purchase.refund_reference = order.refund_reference
        purchase.save(update_fields=['status', 'refund_reference'])
    else:
        raise Problem('不允许此状态变更。已完成订单不可重复扣款。', 409)
    order.version += 1
    order.save()
    audit(actor, f'order.{action}', order, before=before, after=order.status,
          cost_cents=order.cost_cents, version=order.version)
    return order


@transaction.atomic
def close_purchase(actor, pk, data):
    purchase = Purchase.objects.select_for_update().get(pk=pk)
    if purchase.status == Purchase.State.UNPAID:
        purchase.status = Purchase.State.CLOSED
    elif purchase.status == Purchase.State.ISSUED:
        voucher = Voucher.objects.select_for_update().get(purchase=purchase)
        if voucher.status != Voucher.State.ACTIVE:
            raise Problem('卡密已核销，请从充值订单办理退款。', 409)
        if data.get('confirmed') is not True:
            raise Problem('请确认已实际退回款项。')
        purchase.refund_reference = text_field(data, 'reference', 6)
        purchase.status = Purchase.State.REFUNDED
        voucher.status = Voucher.State.REVOKED
        voucher.save(update_fields=['status'])
    else:
        raise Problem('该申请已关闭。', 409)
    purchase.save()
    audit(actor, 'purchase.closed', purchase, status=purchase.status)


@transaction.atomic
def reissue_voucher(actor, pk, data):
    purchase = Purchase.objects.select_for_update().get(pk=pk)
    if purchase.status != Purchase.State.ISSUED or data.get('confirmed') is not True:
        raise Problem('请确认购买者身份，且申请必须处于已发卡状态。', 409)
    voucher = Voucher.objects.select_for_update().get(purchase=purchase)
    if voucher.status != Voucher.State.ACTIVE or voucher.expires_at <= timezone.now():
        raise Problem('只允许重置未核销、未过期的卡密。', 409)
    raw = 'AR-' + secrets.token_hex(20).upper()
    voucher.digest = digest(raw)
    voucher.hint = raw[-6:]
    voucher.save(update_fields=['digest', 'hint'])
    audit(actor, 'voucher.reissued', voucher, purchase=str(pk))
    return raw
