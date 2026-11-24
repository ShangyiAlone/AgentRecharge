import re
from base64 import b64encode
from datetime import timedelta
from functools import lru_cache
from io import BytesIO

import segno

from django.conf import settings
from django.core.validators import validate_email
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET

from .catalog_views import available_products
from .models import Product, USDTCheckout
from django.db.models import Q
from .security import Problem, decrypt, text_field, throttle
from .usdt import CHECK_PERIOD, create_quote, networks
from .views import endpoint, ip

NETWORK_LABELS = {
    'tron': 'TRON (TRC-20)', 'bsc': 'BNB Smart Chain (BEP-20)',
    'tron-shasta': 'TRON Shasta (Testnet)', 'bsc-testnet': 'BNB Smart Chain (Testnet)',
}


def eligible_products():
    return available_products().filter(Q(platform='GPT', sale_cents__lte=settings.MAX_ORDER_CENTS)
                                      | Q(platform__in=Product.PHYSICAL_PLATFORMS), usdt_cents__gt=0)


@require_GET
@ensure_csrf_cookie
def checkout(request, pk):
    enabled = networks()
    if not enabled:
        raise Http404
    product = get_object_or_404(eligible_products(), pk=pk)
    return render(request, 'usdt_checkout.html', {
        'product': product, 'networks': [(key, NETWORK_LABELS[key]) for key in enabled],
        'test_mode': all(key in ('tron-shasta', 'bsc-testnet') for key in enabled),
    })


@sensitive_variables('data', 'email', 'shipping')
@endpoint(['POST'])
def create(request, data, pk):
    if not networks():
        raise Problem('USDT 支付暂不可用。', 404)
    throttle('usdt_create_ip', ip(request), 6, 3600)
    throttle('usdt_create_total', 'all', 120, 3600)
    email = text_field(data, 'email', maximum=254)
    validate_email(email)
    if email != data.get('confirm_email'):
        raise Problem('两次输入的邮箱不一致。')
    throttle('usdt_create_email', email.lower(), 5, 3600)
    network = data.get('network')
    if not isinstance(network, str):
        raise Problem('请选择付款网络。')
    product = eligible_products().get(pk=pk)
    shipping = None
    if product.is_physical:
        shipping = {}
        for key, label, minimum, maximum in (
            ('recipient_name', '收件人', 1, 80), ('recipient_phone', '联系电话', 6, 40),
            ('shipping_address', '完整收货地址', 8, 500)):
            try:
                shipping[key] = text_field(data, key, minimum=minimum, maximum=maximum)
            except Problem:
                raise Problem(f'请正确填写{label}。') from None
    order = create_quote(product, network, email, shipping=shipping)
    order_id = str(order.pk)
    recent = request.session.get('usdt_orders', [])[:19]
    saved = request.session.get('usdt_order_recipients', {})
    request.session['usdt_orders'] = [order_id, *recent]
    # The worker clears the delivery address after sending. Keep an encrypted
    # copy scoped to the browser session so buyers can still check their receipt.
    request.session['usdt_order_recipients'] = {
        **{key: saved[key] for key in recent if key in saved},
        order_id: order.email_encrypted,
    }
    return state_json(order, request.session)


@lru_cache(maxsize=32)
def address_qr(address):
    image = BytesIO()
    segno.make_qr(address, error='m').save(image, kind='png', scale=8, border=4, light='white')
    return 'data:image/png;base64,' + b64encode(image.getvalue()).decode('ascii')


@sensitive_variables('recipient')
def state_json(order, session):
    before_deadline = order.expires_at > timezone.now()
    if order.fulfillment == 'physical' and order.txid:
        status = 'test_paid' if order.network in ('tron-shasta', 'bsc-testnet') else ('shipped' if order.shipped_at else 'paid')
    elif order.mail_id:
        status = 'sent'
    elif order.txid:
        status = 'mail_pending' if order.mail_retry_at else 'mail_review'
    elif order.payment_mismatch:
        status = 'mismatch'
    elif order.candidate_txid:
        status = 'checking'
    elif not before_deadline:
        status = 'expired'
    else:
        status = 'awaiting'
    units, fraction = divmod(order.micro_amount, 1_000_000)
    recipient = order.email_encrypted or session.get('usdt_order_recipients', {}).get(str(order.pk))
    return {
        'id': str(order.pk), 'expires_at': order.expires_at, 'status': status,
        'network': NETWORK_LABELS[order.network], 'address': order.address,
        'contract': order.contract, 'amount': f'{units}.{fraction:06d}',
        'email': decrypt(recipient) if recipient else None,
        'fulfillment': order.fulfillment, 'carrier': order.carrier, 'tracking_number': order.tracking_number,
        'address_qr': address_qr(order.address) if (
            before_deadline and status in ('awaiting', 'mismatch') and order.network in networks()
        ) else None,
    }


@endpoint(['GET', 'POST'])
def order_status(request, data, pk):
    if str(pk) not in request.session.get('usdt_orders', []):
        raise Problem('订单不存在。', 404)
    if request.method == 'GET':
        return state_json(USDTCheckout.objects.get(pk=pk), request.session)
    throttle('usdt_confirm_ip', ip(request), 20, 600)
    supplied = data.get('txid')
    if not isinstance(supplied, str) or not re.fullmatch(r'(?:0x)?[0-9a-fA-F]{64}', supplied.strip(), re.I):
        raise Problem('请输入正确的交易哈希（TxID）。')
    txid = supplied.strip().lower().removeprefix('0x')
    with transaction.atomic():
        order = USDTCheckout.objects.select_for_update().get(pk=pk)
        if order.txid or order.candidate_txid == txid:
            return state_json(order, request.session)
        if order.network not in networks() or timezone.now() > order.expires_at + CHECK_PERIOD:
            raise Problem('订单已超过自动核对期限，请联系客服。', 409)
        order.candidate_txid = txid
        order.check_at = timezone.now()
        order.payment_mismatch = False
        order.save(update_fields=['candidate_txid', 'check_at', 'payment_mismatch'])
    return state_json(order, request.session)
