import json
import time
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from recharge.models import AuditEvent, Product, RedeemCard, USDTCheckout
from recharge.security import decrypt
from recharge.usdt import CHECK_PERIOD, check_due_payments, release_expired_stock, send_due_mail

TXID = 'ac' * 32
SHIPPING = {'recipient_name': '测试收件人', 'recipient_phone': '+86 13000000000',
            'shipping_address': '中国 测试市测试区 测试路 123 号 100000'}


@override_settings(USDT_MODE='mainnet', USDT_ISSUER='hardware-merchant', RESEND_API_KEY='synthetic',
                   USDT_TRON_ADDRESS='TJmmqjb1DK9TTZbQXzRQ2AuA94z4gKAPFh', TRONGRID_API_KEY='synthetic',
                   USDT_BSC_ADDRESS='', BSC_RPC_URL='')
class PhysicalProductsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.operator = get_user_model().objects.create_user('hardware-merchant', is_staff=True)
        call_command('seed_hardware', stdout=StringIO())
        cls.card = Product.objects.get(platform='eSIM 空白卡')
        cls.reader = Product.objects.get(platform='eSIM 读卡器')

    def admin(self, csrf=False):
        client = Client(enforce_csrf_checks=csrf)
        client.force_login(self.operator)
        session = client.session
        session['operator_mfa_at'] = time.time()
        session.save()
        return client

    def quote(self, product=None, **changes):
        return self.client.post(f'/api/usdt/products/{(product or self.card).pk}', {
            'network': 'tron', 'email': 'buyer@example.test', 'confirm_email': 'buyer@example.test',
            **SHIPPING, **changes}, content_type='application/json')

    def pay(self, order):
        self.client.post(f'/api/usdt/orders/{order.pk}', {'txid': TXID}, content_type='application/json')
        with patch('recharge.usdt_chain.confirmed_payment', return_value=True):
            check_due_payments(timezone.now())
        order.refresh_from_db()

    def test_products_are_usdt_only_and_seed_is_safe_to_repeat(self):
        for product, price in ((self.card, '9.90'), (self.reader, '25.00')):
            self.assertIsNone(product.sale_cents)
            detail = self.client.get(f'/products/{product.pk}')
            self.assertContains(detail, price + ' <small>USDT</small>')
            self.assertContains(detail, '仅支持 USDT 支付')
            self.assertNotContains(detail, '<small>CNY</small>')
            self.assertNotContains(detail, '¥')
            self.assertContains(detail, '库存')
            checkout = self.client.get(f'/products/{product.pk}/usdt')
            self.assertContains(checkout, 'name="shipping_address"')
            self.assertContains(checkout, '收件人')
            self.assertNotContains(checkout, 'class="button" href="/redeem"')
            self.assertContains(self.client.get('/products', {'type': product.platform}), price + ' USDT')
        Product.objects.filter(pk=self.card.pk).update(stock=7, usdt_cents=1200, active=False)
        call_command('seed_hardware', stdout=StringIO())
        self.card.refresh_from_db()
        self.assertEqual((self.card.stock, self.card.usdt_cents, self.card.active), (7, 1200, False))

    def test_catalog_has_direct_usdt_checkout_links_only_when_available(self):
        for product in (self.card, self.reader):
            url = '/products'
            query = {'type': product.platform}
            listing = self.client.get(url, query)
            self.assertContains(listing, f'href="/products/{product.pk}/usdt"')
            self.assertContains(listing, 'TRON (TRC-20)')
            with override_settings(USDT_MODE=''):
                self.assertNotContains(self.client.get(url, query), f'href="/products/{product.pk}/usdt"')
            Product.objects.filter(pk=product.pk).update(stock=0)
            self.assertNotContains(self.client.get(url, query), f'href="/products/{product.pk}/usdt"')

    def test_quote_requires_shipping_and_reserves_one_unit_without_overselling(self):
        self.assertEqual(self.quote(shipping_address='').status_code, 400)
        self.card.refresh_from_db()
        self.assertEqual(self.card.stock, 100)
        Product.objects.filter(pk=self.card.pk).update(stock=1)
        result = self.quote()
        self.assertEqual(result.status_code, 200)
        order = USDTCheckout.objects.get(pk=result.json()['id'])
        self.assertEqual(order.fulfillment, 'physical')
        self.assertTrue(order.stock_reserved)
        self.assertEqual(json.loads(decrypt(order.shipping_encrypted)), SHIPPING)
        self.assertNotIn(SHIPPING['recipient_phone'], order.shipping_encrypted)
        self.assertNotIn('shipping_address', result.json())
        self.card.refresh_from_db()
        self.assertEqual(self.card.stock, 0)
        self.assertEqual(self.quote().status_code, 409)
        self.assertEqual(USDTCheckout.objects.count(), 1)
        self.assertNotContains(self.client.get(f'/products/{self.card.pk}'), '使用 USDT 付款')
        self.assertEqual(Client().get(f'/api/usdt/orders/{order.pk}').status_code, 404)

    def test_physical_payment_never_mints_a_gpt_card_and_shipping_is_private(self):
        order = USDTCheckout.objects.get(pk=self.quote(self.reader).json()['id'])
        self.pay(order)
        self.pay(order)  # Worker/TxID retries cannot double-fulfill or reduce inventory twice.
        self.assertEqual(order.txid, TXID)
        self.assertEqual(order.code_encrypted, '')
        self.assertIsNone(order.card_id)
        self.assertEqual(RedeemCard.objects.count(), 0)
        self.reader.refresh_from_db()
        self.assertEqual(self.reader.stock, 99)
        self.assertEqual(self.client.get(f'/api/usdt/orders/{order.pk}').json()['status'], 'paid')
        self.assertEqual(Client().get('/api/ops/shipments').status_code, 401)
        stale = self.admin()
        session = stale.session
        session['operator_mfa_at'] = 0
        session.save()
        self.assertEqual(stale.get('/api/ops/shipments').status_code, 401)
        admin = self.admin()
        items = admin.get('/api/ops/shipments').json()['items']
        self.assertEqual(items[0]['shipping'], SHIPPING)
        data = {'carrier': '测试快递', 'tracking_number': 'TEST-001'}
        url = f'/api/ops/shipments/{order.pk}/ship'
        self.assertEqual(self.admin(csrf=True).post(url, data, content_type='application/json').status_code, 403)
        self.assertEqual(admin.post(url, data, content_type='application/json').status_code, 200)
        self.assertEqual(admin.post(url, data, content_type='application/json').status_code, 200)
        self.assertEqual(admin.post(url, {**data, 'tracking_number': 'OTHER'}, content_type='application/json').status_code, 409)
        state = self.client.get(f'/api/usdt/orders/{order.pk}').json()
        self.assertEqual((state['status'], state['tracking_number']), ('shipped', 'TEST-001'))
        self.assertNotIn(SHIPPING['recipient_phone'], json.dumps(list(AuditEvent.objects.values('metadata'))))

    def test_receipt_email_contains_no_redemption_code(self):
        order = USDTCheckout.objects.get(pk=self.quote().json()['id'])
        self.pay(order)
        with patch('recharge.usdt_chain.post_json', return_value={'id': 'physical-mail'}) as send:
            send_due_mail(timezone.now())
        payload = send.call_args.args[1]
        self.assertIn('实物订单付款确认', payload['subject'])
        self.assertIn('48 小时', payload['text'])
        self.assertNotIn('/redeem', payload['text'])
        self.assertNotIn(SHIPPING['recipient_phone'], payload['text'])

    def test_expired_unpaid_stock_is_released_once_after_verification_window(self):
        order = USDTCheckout.objects.get(pk=self.quote().json()['id'])
        USDTCheckout.objects.filter(pk=order.pk).update(expires_at=timezone.now() - CHECK_PERIOD - timedelta(minutes=1))
        release_expired_stock(timezone.now())
        release_expired_stock(timezone.now())
        self.card.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(self.card.stock, 100)
        self.assertFalse(order.stock_reserved)
        self.assertEqual(order.shipping_encrypted, '')

    @override_settings(USDT_MODE='testnet', USDT_TEST_EMAIL='buyer@example.test')
    def test_testnet_receipt_does_not_fulfill_or_consume_real_inventory(self):
        order = USDTCheckout.objects.get(pk=self.quote(network='tron-shasta').json()['id'])
        self.pay(order)
        self.card.refresh_from_db()
        self.assertEqual(self.card.stock, 100)
        self.assertEqual(self.client.get(f'/api/usdt/orders/{order.pk}').json()['status'], 'test_paid')
        self.assertEqual(self.admin().post(f'/api/ops/shipments/{order.pk}/ship',
            {'carrier': '测试', 'tracking_number': 'TEST'}, content_type='application/json').status_code, 409)

    def test_product_manager_preserves_usdt_only_pricing_and_validates_stock(self):
        data = {'id': str(self.card.pk), 'name': self.card.name, 'platform': self.card.platform,
                'description': self.card.description, 'active': True, 'sale_cents': None,
                'usdt_cents': 1090, 'stock': 50, 'target_label': '收件人', 'target_help': '用于配送'}
        admin = self.admin()
        self.assertEqual(admin.post('/api/ops/products', data, content_type='application/json').status_code, 200)
        self.card.refresh_from_db()
        self.assertEqual((self.card.usdt_cents, self.card.stock, self.card.sale_cents), (1090, 50, None))
        for stock in (-1, True, None, 1.5):
            self.assertEqual(admin.post('/api/ops/products', {**data, 'stock': stock}, content_type='application/json').status_code, 400)
        self.assertEqual(admin.post('/api/ops/products', {**data, 'usdt_cents': None}, content_type='application/json').status_code, 400)
