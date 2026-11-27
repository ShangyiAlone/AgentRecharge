"""一次性支付卡池。

安全边界：
- 卡号、CVV、持卡人和账单地址只用 DATA_KEY 加密后写入数据库；
- 列表接口永远只返回卡组织 + 尾号 + 有效期；
- 查看完整卡资料需要新的运营二次验证（endpoint staff=True 已校验 MFA 窗口）、
  限流并写审计；
- 卡一旦标记为「已使用」，完整卡号与 CVV 立即擦除，只留下尾号、使用时间和订单，
  因为它们会保留在客户账单中，平台不再需要、也不应继续保存完整资料。
"""
import json
import re
import uuid
from datetime import datetime, timedelta, timezone as dt_timezone

from django.db import transaction
from django.utils import timezone

from .models import PaymentCard, RedemptionOrder
from .security import Problem, decrypt, digest, encrypt, text_field, throttle
from .services import audit

MAX_CARDS = 2000
CARD_NUMBER_RE = re.compile(r'\d{12,19}')
COUNTRY_RE = re.compile(r'[A-Z]{2}')
CURRENCY_RE = re.compile(r'[A-Z]{3}')
REFERENCE_RE = re.compile(r'[A-Za-z0-9._\-:/]{4,120}')


def normalize_number(raw):
    if not isinstance(raw, str):
        raise Problem('卡号格式不正确。')
    number = re.sub(r'[\s\-]', '', raw)
    if not CARD_NUMBER_RE.fullmatch(number):
        raise Problem('卡号应为 12–19 位数字。')
    if not luhn_valid(number):
        raise Problem('卡号校验位不正确，请核对后重试。')
    return number


def luhn_valid(number):
    total = 0
    for index, char in enumerate(reversed(number)):
        digit = int(char)
        if index % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def detect_brand(number):
    if number.startswith('4'):
        return 'visa'
    if re.match(r'(5[1-5]|2[2-7])', number):
        return 'mastercard'
    if re.match(r'3[47]', number):
        return 'amex'
    if number.startswith('35'):
        return 'jcb'
    if number.startswith('62'):
        return 'unionpay'
    if number.startswith('6'):
        return 'discover'
    return 'other'


def card_fingerprint(number=None, label='', last4='', exp_month=0, exp_year=0):
    material = number or f'meta:{label}:{last4}:{exp_month}:{exp_year}'
    return digest('payment-card:' + material)


def mask_email(email):
    if not email or '@' not in email:
        return ''
    local, domain = email.rsplit('@', 1)
    return (local[:1] or '*') + '***@' + domain


def card_json(card):
    """Operator list/detail payload; never includes the full number or CVV."""
    return {
        'id': str(card.pk), 'label': card.label, 'brand': card.brand, 'last4': card.last4,
        'exp_month': card.exp_month, 'exp_year': card.exp_year,
        'billing_country': card.billing_country, 'currency': card.currency,
        'balance_cents': card.balance_cents, 'status': card.status, 'note': card.note,
        'has_number': card.has_number, 'has_cvv': card.has_cvv,
        'order_id': str(card.order_id) if card.order_id else None,
        'reserved_at': card.reserved_at.isoformat() if card.reserved_at else None,
        'used_at': card.used_at.isoformat() if card.used_at else None,
        'used_account_masked': card.used_account_masked,
        'charged_cents': card.charged_cents, 'charge_reference': card.charge_reference,
        'secrets_wiped_at': card.secrets_wiped_at.isoformat() if card.secrets_wiped_at else None,
        'created_at': card.created_at.isoformat(),
        'agent_id': str(card.agent_id) if card.agent_id else None,
        'agent_name': card.agent.name if card.agent_id else '',
    }


def _owned(qs, agent):
    return qs.filter(agent=agent) if agent is not None else qs


def reveal_json(card):
    if not card.has_number and not card.has_cvv:
        raise Problem('这张卡的完整资料已在使用后擦除，只剩尾号和账单记录。', 410)
    billing = {}
    if card.billing_encrypted:
        try:
            billing = json.loads(decrypt(card.billing_encrypted))
        except (ValueError, TypeError):
            billing = {}
    return {
        'id': str(card.pk), 'label': card.label, 'brand': card.brand,
        'number': decrypt(card.number_encrypted) if card.number_encrypted else '',
        'last4': card.last4, 'exp_month': card.exp_month, 'exp_year': card.exp_year,
        'cvv': decrypt(card.cvv_encrypted) if card.cvv_encrypted else '',
        'holder': decrypt(card.holder_encrypted) if card.holder_encrypted else '',
        'billing_country': card.billing_country, 'currency': card.currency,
        'billing': billing,
    }


def _billing_field(data, key, maximum=120):
    value = data.get(key, '')
    if value is None:
        return ''
    if not isinstance(value, str):
        raise Problem('账单地址格式不正确。')
    value = value.strip()
    if len(value) > maximum or any(ord(char) < 32 and char != '\t' or ord(char) == 127 for char in value):
        raise Problem('账单地址格式不正确。')
    return value


def _expiry(data):
    month, year = data.get('exp_month'), data.get('exp_year')
    if type(month) is not int or type(year) is not int or not 1 <= month <= 12 or not 2024 <= year <= 2100:
        raise Problem('有效期格式不正确。')
    now = timezone.now()
    if (year, month) < (now.year, now.month):
        raise Problem('这张卡已过期。')
    return month, year


def _country(data, key='billing_country'):
    value = data.get(key, '')
    if not isinstance(value, str):
        raise Problem('国家代码格式不正确。')
    value = value.strip().upper()
    if value and not COUNTRY_RE.fullmatch(value):
        raise Problem('国家代码请填写两位字母，例如 PH。')
    return value


def _currency(data):
    value = str(data.get('currency', 'PHP')).strip().upper()
    if not CURRENCY_RE.fullmatch(value):
        raise Problem('币种请填写三位字母，例如 PHP。')
    return value


@transaction.atomic
def create_card(actor, data, agent=None):
    throttle('card_create', str(actor.pk), 60, 600)
    if PaymentCard.objects.filter(agent=agent).count() >= MAX_CARDS:
        raise Problem('支付卡数量已达上限。')
    label = text_field(data, 'label', 1, 60)
    number = normalize_number(data.get('number')) if data.get('number') else ''
    last4 = number[-4:] if number else str(data.get('last4', '')).strip()
    if not re.fullmatch(r'\d{4}', last4):
        raise Problem('没有完整卡号时，必须填写卡号后四位。')
    month, year = _expiry(data)
    brand = detect_brand(number) if number else str(data.get('brand', 'other')).strip().lower()
    if brand not in ('visa', 'mastercard', 'amex', 'jcb', 'unionpay', 'discover', 'other'):
        brand = 'other'
    cvv = data.get('cvv', '')
    if cvv and (not isinstance(cvv, str) or not re.fullmatch(r'\d{3,4}', cvv.strip())):
        raise Problem('CVV 应为 3–4 位数字。')
    holder = _billing_field(data, 'holder', 80)
    billing = {
        'line1': _billing_field(data, 'line1'), 'line2': _billing_field(data, 'line2'),
        'city': _billing_field(data, 'city', 80), 'state': _billing_field(data, 'state', 80),
        'postal': _billing_field(data, 'postal', 24),
    }
    fingerprint = card_fingerprint(number or None, label, last4, month, year)
    if PaymentCard.objects.filter(fingerprint=fingerprint).exists():
        raise Problem('这张卡已存在，不能重复录入。', 409)
    balance = data.get('balance_cents')
    if balance is not None and (type(balance) is not int or balance < 0 or balance > 100_000_000):
        raise Problem('卡内余额格式不正确。')
    card = PaymentCard.objects.create(
        label=label, brand=brand, number_encrypted=encrypt(number) if number else '',
        last4=last4, fingerprint=fingerprint, exp_month=month, exp_year=year,
        cvv_encrypted=encrypt(cvv.strip()) if cvv else '',
        holder_encrypted=encrypt(holder) if holder else '',
        billing_country=_country(data), billing_encrypted=encrypt(json.dumps(billing)) if any(billing.values()) else '',
        currency=_currency(data), balance_cents=balance, note=_billing_field(data, 'note', 240),
        created_by=actor, agent=agent,
    )
    audit(actor, 'payment_card.created', card, brand=brand, last4=last4,
          country=card.billing_country, agent=str(agent.pk) if agent else '')
    return card


@transaction.atomic
def update_card(actor, pk, data, agent=None):
    throttle('card_update', str(actor.pk), 120, 600)
    card = _owned(PaymentCard.objects.select_for_update(), agent).get(pk=pk)
    if card.status != PaymentCard.State.AVAILABLE:
        raise Problem('只有未使用的卡可以修改；已预留或已使用的卡请保持原记录。', 409)
    if 'label' in data:
        card.label = text_field(data, 'label', 1, 60)
    if 'number' in data and data.get('number'):
        number = normalize_number(data['number'])
        fingerprint = card_fingerprint(number)
        if PaymentCard.objects.exclude(pk=card.pk).filter(fingerprint=fingerprint).exists():
            raise Problem('这张卡已存在，不能重复录入。', 409)
        card.number_encrypted = encrypt(number)
        card.last4, card.brand, card.fingerprint = number[-4:], detect_brand(number), fingerprint
    if 'exp_month' in data or 'exp_year' in data:
        card.exp_month, card.exp_year = _expiry({**{
            'exp_month': card.exp_month, 'exp_year': card.exp_year}, **data})
    if 'cvv' in data:
        cvv = data.get('cvv') or ''
        if cvv and (not isinstance(cvv, str) or not re.fullmatch(r'\d{3,4}', cvv.strip())):
            raise Problem('CVV 应为 3–4 位数字。')
        card.cvv_encrypted = encrypt(cvv.strip()) if cvv else ''
    if 'holder' in data:
        holder = _billing_field(data, 'holder', 80)
        card.holder_encrypted = encrypt(holder) if holder else ''
    if any(key in data for key in ('line1', 'line2', 'city', 'state', 'postal')):
        billing = {'line1': _billing_field(data, 'line1'), 'line2': _billing_field(data, 'line2'),
                   'city': _billing_field(data, 'city', 80), 'state': _billing_field(data, 'state', 80),
                   'postal': _billing_field(data, 'postal', 24)}
        card.billing_encrypted = encrypt(json.dumps(billing)) if any(billing.values()) else ''
    if 'billing_country' in data:
        card.billing_country = _country(data)
    if 'currency' in data:
        card.currency = _currency(data)
    if 'balance_cents' in data:
        balance = data.get('balance_cents')
        if balance is not None and (type(balance) is not int or balance < 0 or balance > 100_000_000):
            raise Problem('卡内余额格式不正确。')
        card.balance_cents = balance
    if 'note' in data:
        card.note = _billing_field(data, 'note', 240)
    card.save()
    audit(actor, 'payment_card.updated', card, last4=card.last4)
    return card


def reveal_card(actor, pk, agent=None):
    throttle('card_reveal', str(actor.pk), 30, 600)
    card = _owned(PaymentCard.objects, agent).get(pk=pk)
    payload = reveal_json(card)
    audit(actor, 'payment_card.revealed', card, last4=card.last4,
          agent=str(agent.pk) if agent else '')
    return payload


def set_active(actor, pk, active, agent=None):
    with transaction.atomic():
        card = _owned(PaymentCard.objects.select_for_update(), agent).get(pk=pk)
        if active:
            if card.status != PaymentCard.State.DISABLED:
                raise Problem('只有已停用的卡可以重新启用。', 409)
            card.status = PaymentCard.State.AVAILABLE
        else:
            if card.status != PaymentCard.State.AVAILABLE:
                raise Problem('只有未使用的卡可以停用。', 409)
            card.status = PaymentCard.State.DISABLED
        card.save(update_fields=['status', 'updated_at'])
    audit(actor, 'payment_card.enabled' if active else 'payment_card.disabled', card, last4=card.last4)
    return card


def _open_order(pk):
    try:
        order = RedemptionOrder.objects.select_for_update().get(pk=uuid.UUID(str(pk)))
    except (ValueError, TypeError):
        raise Problem('订单标识不正确。') from None
    except RedemptionOrder.DoesNotExist:
        raise Problem('订单不存在。', 404)
    if order.status not in ('queued', 'processing'):
        raise Problem('此订单已停止履约，不能再绑定支付卡。', 409)
    return order


@transaction.atomic
def reserve_card(actor, pk, data):
    throttle('card_reserve', str(actor.pk), 120, 600)
    order = _open_order(uuid.UUID(str(data.get('order_id', ''))))
    if PaymentCard.objects.filter(order=order).exists():
        raise Problem('该订单已经绑定支付卡，请先解除。', 409)
    card = PaymentCard.objects.select_for_update().get(pk=pk)
    if card.agent_id != order.agent_id:
        raise Problem('这张卡属于其他卡池，不能用于此订单。', 409)
    if card.status != PaymentCard.State.AVAILABLE:
        raise Problem('这张卡已预留、已使用或已停用。', 409)
    session_country = str((order.session_regions or {}).get('country', '')).strip().upper()
    if session_country and card.billing_country != session_country:
        raise Problem(f'卡的账单国（{card.billing_country or "未填写"}）与会话国（{session_country}）不一致，不能用于本单。', 409)
    card.status, card.order, card.reserved_at = PaymentCard.State.RESERVED, order, timezone.now()
    card.save(update_fields=['status', 'order', 'reserved_at', 'updated_at'])
    audit(actor, 'payment_card.reserved', card, order=str(order.pk), last4=card.last4)
    return card


@transaction.atomic
def release_card(actor, pk, data):
    throttle('card_release', str(actor.pk), 120, 600)
    card = PaymentCard.objects.select_for_update().get(pk=pk)
    if card.status != PaymentCard.State.RESERVED:
        raise Problem('只有已预留的卡可以解除。', 409)
    if data.get('confirmed') is not True:
        raise Problem('请确认这张卡确实没有扣款。')
    order_id = card.order_id
    card.status, card.order, card.reserved_at = PaymentCard.State.AVAILABLE, None, None
    card.save(update_fields=['status', 'order', 'reserved_at', 'updated_at'])
    audit(actor, 'payment_card.released', card, order=str(order_id), last4=card.last4)
    return card


def parse_used_at(value):
    if value in (None, ''):
        return timezone.now()
    if not isinstance(value, str):
        raise Problem('使用时间格式不正确。')
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise Problem('使用时间格式不正确。') from None
    if timezone.is_naive(moment):
        moment = timezone.make_aware(moment, dt_timezone.utc)
    now = timezone.now()
    if moment > now + timedelta(minutes=5):
        raise Problem('使用时间不能晚于当前时间。')
    if moment < now - timedelta(days=400):
        raise Problem('使用时间过早，请核对日期。')
    return moment


@transaction.atomic
def mark_used(actor, pk, data):
    throttle('card_use', str(actor.pk), 120, 600)
    card = PaymentCard.objects.select_for_update().get(pk=pk)
    if card.status == PaymentCard.State.USED:
        raise Problem('这张卡已经登记为已使用，不能重复使用。', 409)
    if card.status == PaymentCard.State.DISABLED:
        raise Problem('这张卡已停用。', 409)
    if data.get('confirmed') is not True:
        raise Problem('请确认银行已真实扣款。')
    if card.status == PaymentCard.State.RESERVED:
        order = card.order
    else:
        order = _open_order(uuid.UUID(str(data.get('order_id', ''))))
        if PaymentCard.objects.filter(order=order).exists():
            raise Problem('该订单已经绑定其他支付卡。', 409)
    if card.agent_id != order.agent_id:
        raise Problem('这张卡属于其他卡池，不能用于此订单。', 409)
    session_country = str((order.session_regions or {}).get('country', '')).strip().upper()
    if session_country and card.billing_country != session_country:
        raise Problem(f'卡的账单国（{card.billing_country or "未填写"}）与会话国（{session_country}）不一致，不能用于本单。', 409)
    moment = parse_used_at(data.get('used_at'))
    reference = str(data.get('reference', '')).strip()
    if reference and not REFERENCE_RE.fullmatch(reference):
        raise Problem('支付流水格式不正确。')
    charged = data.get('charged_cents')
    if charged is not None and (type(charged) is not int or charged < 0 or charged > 100_000_000):
        raise Problem('扣款金额格式不正确。')
    card.status = PaymentCard.State.USED
    card.order = order
    card.used_at = moment
    card.used_account_masked = mask_email(decrypt(order.email_encrypted))
    card.charged_cents = charged
    card.charge_reference = reference
    # 一次性卡：使用后不再保留完整卡号/CVV/持卡人/账单地址，只保留可对账的尾号与时间。
    card.number_encrypted = ''
    card.cvv_encrypted = ''
    card.holder_encrypted = ''
    card.billing_encrypted = ''
    card.secrets_wiped_at = timezone.now()
    card.save()
    audit(actor, 'payment_card.used', card, order=str(order.pk), last4=card.last4,
          used_at=moment.isoformat(), charged_cents=charged)
    return card


def available_cards_for(order):
    query = PaymentCard.objects.filter(status=PaymentCard.State.AVAILABLE,
                                       agent_id=order.agent_id)
    country = str((order.session_regions or {}).get('country', '')).strip().upper()
    if country:
        query = query.filter(billing_country=country)
    return query.order_by('created_at')
