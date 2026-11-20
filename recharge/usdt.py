"""On-chain order matching and durable email delivery."""
import logging
import secrets
from datetime import timedelta
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import usdt_chain
from .card_mail import CARD_TEMPLATE_VERSION, card_delivery
from .models import USDTCheckout
from .redemption import generate_card
from .security import Problem, decrypt, encrypt
from .services import audit
from .usdt_chain import ChainUnavailable

logger = logging.getLogger(__name__)
PAYMENT_PERIOD = timedelta(minutes=30)
CHECK_PERIOD = timedelta(days=2)
MAIL_RETRY_PERIOD = timedelta(hours=23)


def networks():
    mode = settings.USDT_MODE
    if mode not in ('testnet', 'mainnet') or not settings.RESEND_API_KEY:
        return {}
    if (mode == 'testnet' and not settings.USDT_TEST_EMAIL) or (mode == 'mainnet' and not settings.USDT_ISSUER):
        return {}
    tron, bsc = ('tron-shasta', 'bsc-testnet') if mode == 'testnet' else ('tron', 'bsc')
    bsc_contract = usdt_chain.CONTRACTS.get(bsc, settings.USDT_BSC_TEST_CONTRACT)
    rpc_url = urlsplit(settings.BSC_RPC_URL)
    candidates = (
        (tron, settings.USDT_TRON_ADDRESS, usdt_chain.CONTRACTS[tron], bool(settings.TRONGRID_API_KEY)),
        (bsc, settings.USDT_BSC_ADDRESS, bsc_contract, rpc_url.scheme == 'https' and bool(rpc_url.hostname)),
    )
    result = {}
    for network, address, contract, configured in candidates:
        if configured:
            try:
                if usdt_chain.address_hex(network, address) == usdt_chain.address_hex(network, contract):
                    continue
            except ValueError:
                continue
            result[network] = (address if network.startswith('tron') else address.lower(), contract)
    return result


def create_quote(product, network, email):
    config = networks().get(network)
    if not config:
        raise Problem('所选付款网络暂不可用。', 503)
    if network in ('tron-shasta', 'bsc-testnet') and email != settings.USDT_TEST_EMAIL:
        raise Problem('测试网络仅接受指定的测试邮箱。')
    if settings.USDT_MODE == 'mainnet' and not issuer():
        raise Problem('收款暂不可用，请联系商家。', 503)
    if not product.usdt_cents or not 2 <= len(product.name.strip()) <= 80:
        raise Problem('该商品暂未开通 USDT。', 404)
    address, contract = config
    encrypted = encrypt(email)
    for _ in range(15):
        # Each address uses every amount at most once, including expired orders.
        amount = product.usdt_cents * 10_000 + secrets.randbelow(9_999) + 1
        try:
            with transaction.atomic():
                return USDTCheckout.objects.create(
                    product=product, product_name=product.name, face_cents=product.sale_cents,
                    network=network, address=address, contract=contract, micro_amount=amount,
                    email_encrypted=encrypted, expires_at=timezone.now() + PAYMENT_PERIOD,
                )
        except IntegrityError:
            if not USDTCheckout.objects.filter(network=network, address=address, contract=contract,
                                                micro_amount=amount).exists():
                raise
    raise Problem('暂时无法生成唯一付款金额，请稍后重试。', 503)


def issuer():
    return get_user_model().objects.filter(username=settings.USDT_ISSUER, is_active=True, is_staff=True).first()


def accept_payment(order, candidate):
    with transaction.atomic():
        current = USDTCheckout.objects.select_for_update().get(pk=order.pk)
        if current.txid or current.candidate_txid != candidate:
            return
        current.txid = candidate
        current.confirmed_at = timezone.now()
        current.check_at = None
        current.mail_retry_at = current.confirmed_at
        # Persist the transaction claim before issuing a card, inside the same DB transaction.
        current.save(update_fields=['txid', 'confirmed_at', 'check_at', 'mail_retry_at'])
        if current.network in ('tron-shasta', 'bsc-testnet'):
            raw = 'TEST-' + current.pk.hex.upper()
        else:
            actor = issuer()
            if not actor:
                raise ChainUnavailable('USDT issuer is unavailable')
            card, raw = generate_card(actor, {
                'request_key': str(current.pk), 'plan': current.product_name,
                'face_cents': current.face_cents, 'valid_days': 30,
            })
            current.card = card
            audit(actor, 'usdt.confirmed', current, network=current.network, txid=candidate, card_id=str(card.pk))
        current.code_encrypted = encrypt(raw)
        current.save(update_fields=['card', 'code_encrypted'])


def reject_candidate(order, candidate):
    USDTCheckout.objects.filter(pk=order.pk, txid__isnull=True, candidate_txid=candidate).update(
        candidate_txid='', check_at=None, payment_mismatch=True)


def check_due_payments(now):
    due = USDTCheckout.objects.filter(txid__isnull=True, check_at__lte=now).order_by('check_at')[:20]
    for order in due:
        candidate = order.candidate_txid
        # A concurrent worker must claim the same due timestamp before doing remote I/O.
        if not USDTCheckout.objects.filter(pk=order.pk, check_at=order.check_at, txid__isnull=True).update(
            check_at=now + timedelta(minutes=1)
        ):
            continue
        if now > order.expires_at + CHECK_PERIOD:
            reject_candidate(order, candidate)
            continue
        # A checkout belongs to the network on which it was created, even if configuration changes.
        if order.network not in networks():
            continue
        try:
            verified = usdt_chain.confirmed_payment(order, candidate, tron_key=settings.TRONGRID_API_KEY,
                                                    bsc_rpc=settings.BSC_RPC_URL)
            if verified is True:
                accept_payment(order, candidate)
            elif verified is False:
                reject_candidate(order, candidate)
        except IntegrityError:
            if USDTCheckout.objects.filter(network=order.network, txid=candidate).exclude(pk=order.pk).exists():
                reject_candidate(order, candidate)
            else:
                raise
        except (ChainUnavailable, Problem, KeyError, TypeError, ValueError, AttributeError):
            logger.warning('Could not verify USDT order %s on %s', order.pk, order.network)


def send_due_mail(now):
    due = USDTCheckout.objects.filter(mail_retry_at__lte=now, mail_id='').order_by('mail_retry_at')[:20]
    for order in due:
        if order.network not in networks():
            continue
        started = order.mail_started_at or timezone.now()
        if now - started >= MAIL_RETRY_PERIOD:
            USDTCheckout.objects.filter(pk=order.pk, mail_retry_at=order.mail_retry_at).update(mail_retry_at=None)
            continue
        # Resend requires the same body on every retry with the same idempotency key.
        version = order.mail_template_version if order.mail_started_at else CARD_TEMPLATE_VERSION
        if not USDTCheckout.objects.filter(pk=order.pk, mail_retry_at=order.mail_retry_at, mail_id='').update(
            mail_started_at=started, mail_retry_at=now + timedelta(minutes=2), mail_template_version=version
        ):
            continue
        try:
            result = usdt_chain.post_json('https://api.resend.com/emails', {
                'from': settings.USDT_MAIL_FROM,
                'to': [decrypt(order.email_encrypted)],
                **card_delivery(product_name=order.product_name, order_id=order.pk,
                                card_code=decrypt(order.code_encrypted), test_only=order.card_id is None,
                                version=version, cover_path='products/chatgpt-email.jpg'),
            }, {
                'Authorization': 'Bearer ' + settings.RESEND_API_KEY,
                'Idempotency-Key': f'usdt-order/{order.pk}',
                'User-Agent': 'AgentRecharge/1.0',
            })
            mail_id = result.get('id') if isinstance(result, dict) else None
            if not isinstance(mail_id, str) or not 1 <= len(mail_id) <= 64:
                raise ChainUnavailable
        except ChainUnavailable:
            logger.warning('Could not send code for USDT order %s', order.pk)
            continue
        USDTCheckout.objects.filter(pk=order.pk).update(
            mail_id=mail_id, mail_retry_at=None, email_encrypted='', code_encrypted='')
