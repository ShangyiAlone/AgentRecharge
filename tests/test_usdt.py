from base64 import b64decode
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from recharge.models import BlockedIP, Product, RedeemCard, USDTCheckout
from recharge.card_mail import CARD_TEMPLATE_VERSION, card_delivery
from recharge.usdt import check_due_payments, send_due_mail
from recharge.usdt_chain import ChainUnavailable, TRANSFER_TOPIC, address_hex

TRON_ADDRESS = 'TJmmqjb1DK9TTZbQXzRQ2AuA94z4gKAPFh'
BSC_ADDRESS = '0x' + '12' * 20
BSC_TEST_TOKEN = '0x' + '34' * 20
TXID = '0a' * 32


def log(order, amount, prefix=''):
    return {
        'address': prefix + address_hex(order.network, order.contract),
        'topics': [prefix + TRANSFER_TOPIC, prefix + '0' * 64,
                   prefix + address_hex(order.network, order.address).rjust(64, '0')],
        'data': prefix + f'{amount:064x}',
    }


@override_settings(
    USDT_MODE='testnet', USDT_TEST_EMAIL='qa@example.test', RESEND_API_KEY='synthetic',
    USDT_TRON_ADDRESS=TRON_ADDRESS, TRONGRID_API_KEY='synthetic',
    USDT_BSC_ADDRESS=BSC_ADDRESS, USDT_BSC_TEST_CONTRACT=BSC_TEST_TOKEN, BSC_RPC_URL='https://bsc.example.test',
)
class CheckoutTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.product = Product.objects.create(name='GPT Plus', platform='GPT', sale_cents=9900, usdt_cents=1400)
        get_user_model().objects.create_user('merchant', is_staff=True)

    def quote(self, network, client=None, email='qa@example.test'):
        return (client or self.client).post(f'/api/usdt/products/{self.product.pk}', {
            'network': network, 'email': email, 'confirm_email': email,
        }, content_type='application/json')

    def queue(self, order, txid=TXID):
        return self.client.post(f'/api/usdt/orders/{order.pk}', {'txid': txid}, content_type='application/json')

    def tron_receipt(self, order, event):
        return {
            'id': TXID, 'blockTimeStamp': int((order.created_at + timedelta(seconds=2)).timestamp() * 1000),
            'receipt': {'result': 'SUCCESS'}, 'log': [event],
        }

    def test_disabled_or_blocked_checkout(self):
        with override_settings(USDT_MODE=''):
            self.assertEqual(self.quote('tron-shasta').status_code, 404)
            detail = self.client.get(f'/products/{self.product.pk}')
            self.assertNotContains(detail, '使用 USDT 付款')
            self.assertNotContains(detail, 'detail-price-usdt')
        BlockedIP.objects.create(address='127.0.0.1', reason='synthetic')
        self.assertEqual(self.quote('tron-shasta').status_code, 403)

    def test_product_labels_show_only_enabled_payment_networks(self):
        url = f'/products/{self.product.pk}'
        detail = self.client.get(url)
        self.assertContains(detail, 'TRON (TRC-20)')
        self.assertContains(detail, 'BSC (BEP-20)')
        with override_settings(BSC_RPC_URL=''):
            detail = self.client.get(url)
            self.assertContains(detail, 'TRON (TRC-20)')
            self.assertNotContains(detail, 'BSC (BEP-20)')

    def test_product_shows_configured_usdt_price_alongside_cny(self):
        url = f'/products/{self.product.pk}'
        detail = self.client.get(url)
        self.assertContains(detail, '99.00<small>CNY</small>')
        self.assertContains(detail, '14 <small>USDT</small>')
        Product.objects.filter(pk=self.product.pk).update(usdt_cents=10)
        self.assertContains(self.client.get(url), '0.10 <small>USDT</small>')
        Product.objects.filter(pk=self.product.pk).update(usdt_cents=None)
        self.assertNotContains(self.client.get(url), 'detail-price-usdt')

    def test_quote_is_unique_and_private_and_requires_csrf(self):
        self.assertContains(self.client.get(f'/products/{self.product.pk}/usdt'), 'BNB Smart Chain (Testnet)')
        self.assertEqual(self.quote('tron-shasta', Client(enforce_csrf_checks=True)).status_code, 403)
        self.assertEqual(self.quote('tron-shasta', email='wrong@example.test').status_code, 400)
        first = self.quote('tron-shasta').json()
        second = self.quote('tron-shasta').json()
        self.assertNotEqual(first['amount'], second['amount'])
        route = f'/api/usdt/orders/{first["id"]}'
        self.assertEqual(first['email'], 'qa@example.test')
        self.assertEqual(self.client.get(route).json()['email'], first['email'])
        self.assertEqual(Client().get(route).status_code, 404)
        self.assertNotIn(first['email'], USDTCheckout.objects.get(pk=first['id']).email_encrypted)
        self.assertNotIn(first['email'], self.client.session['usdt_order_recipients'][first['id']])

    def test_active_order_exposes_address_qr_until_expiry_or_confirmation(self):
        for network in ('tron-shasta', 'bsc-testnet'):
            with self.subTest(network=network):
                quote = self.quote(network).json()
                self.assertTrue(quote['address_qr'].startswith('data:image/png;base64,'))
                self.assertTrue(b64decode(quote['address_qr'].split(',', 1)[1]).startswith(b'\x89PNG\r\n\x1a\n'))
                order = USDTCheckout.objects.get(pk=quote['id'])
                route = f'/api/usdt/orders/{order.pk}'
                self.assertEqual(self.client.get(route).json()['address_qr'], quote['address_qr'])
                self.assertIsNone(self.queue(order).json()['address_qr'])
                USDTCheckout.objects.filter(pk=order.pk).update(candidate_txid='', expires_at=timezone.now())
                self.assertIsNone(self.client.get(route).json()['address_qr'])

    def test_tron_checks_amount_contract_and_window_then_retries_same_email(self):
        order = USDTCheckout.objects.get(pk=self.quote('tron-shasta').json()['id'])
        self.assertEqual(order.contract, 'TG3XXyExBkPp9nzdajDZsozEu4BkaSJozs')
        for payment in (
            self.tron_receipt(order, log(order, order.micro_amount + 1)),
            self.tron_receipt(order, dict(log(order, order.micro_amount), address='1' * 40)),
            dict(self.tron_receipt(order, log(order, order.micro_amount)), blockTimeStamp=1),
        ):
            self.assertEqual(self.queue(order).json()['status'], 'checking')
            with patch('recharge.usdt_chain.post_json', return_value=payment):
                check_due_payments(timezone.now())
            order.refresh_from_db()
            self.assertTrue(order.payment_mismatch)
            self.assertIsNone(order.txid)

        self.queue(order)
        with patch('recharge.usdt_chain.post_json',
                   return_value=self.tron_receipt(order, log(order, order.micro_amount))) as query:
            check_due_payments(timezone.now())
            self.assertEqual(query.call_args.args[0],
                             'https://api.shasta.trongrid.io/walletsolidity/gettransactioninfobyid')
        order.refresh_from_db()
        self.assertEqual(order.txid, TXID)
        self.assertEqual(RedeemCard.objects.count(), 0)
        self.assertEqual(self.queue(order).json()['status'], 'mail_pending')

        with patch('recharge.usdt_chain.post_json', side_effect=[ChainUnavailable, {'id': 'resend-test'}]) as send:
            send_due_mail(timezone.now())
            send_due_mail(timezone.now() + timedelta(minutes=3))
            self.assertEqual(send.call_count, 2)
            self.assertEqual(send.call_args_list[0], send.call_args_list[1])
            self.assertIn('TEST-', send.call_args.args[1]['text'])
            self.assertIn('仅供测试', send.call_args.args[1]['html'])
            self.assertNotIn('/redeem', send.call_args.args[1]['html'])
            self.assertIn('/static/products/chatgpt-email.jpg', send.call_args.args[1]['html'])
            self.assertEqual(send.call_args.args[2]['User-Agent'], 'AgentRecharge/1.0')
        order.refresh_from_db()
        self.assertEqual(order.mail_id, 'resend-test')
        self.assertEqual(order.code_encrypted, '')
        self.assertEqual(order.email_encrypted, '')
        self.assertEqual(self.client.get(f'/api/usdt/orders/{order.pk}').json()['email'], 'qa@example.test')

    def test_mail_retry_already_started_before_upgrade_keeps_original_body(self):
        order = USDTCheckout.objects.get(pk=self.quote('tron-shasta').json()['id'])
        self.queue(order)
        with patch('recharge.usdt_chain.confirmed_payment', return_value=True):
            check_due_payments(timezone.now())
        USDTCheckout.objects.filter(pk=order.pk).update(mail_started_at=timezone.now())
        with patch('recharge.usdt_chain.post_json', return_value={'id': 'legacy-retry'}) as send:
            send_due_mail(timezone.now())
        payload = send.call_args.args[1]
        self.assertNotIn('html', payload)
        self.assertEqual(payload['text'], f'订单 / Order: {order.pk}\n'
                                          f'卡密 / Code: TEST-{order.pk.hex.upper()}\n'
                                          '仅供测试 / Test only.\n')

    def test_bsc_requires_finalized_matching_block_and_token_precision(self):
        order = USDTCheckout.objects.get(pk=self.quote('bsc-testnet').json()['id'])
        self.queue(order)
        receipt = {'transactionHash': '0x' + TXID, 'status': '0x1', 'blockNumber': '0x4',
                   'blockHash': '0x123', 'logs': [log(order, order.micro_amount * 10**12, '0x')]}
        ripe = {'number': '0x5'}
        block = {'hash': '0x123', 'timestamp': hex(int(order.created_at.timestamp()) + 2)}
        for responses in (['0x61', receipt, {'number': '0x3'}],
                          ['0x61', receipt, ripe, dict(block, hash='0x345')]):
            with patch('recharge.usdt_chain.post_json', side_effect=[{'result': r} for r in responses]):
                check_due_payments(timezone.now())
            order.refresh_from_db()
            self.assertIsNone(order.txid)
            USDTCheckout.objects.filter(pk=order.pk).update(check_at=timezone.now())

        with patch('recharge.usdt_chain.post_json', side_effect=[{'result': r} for r in ('0x61', receipt, ripe, block)]):
            check_due_payments(timezone.now())
        order.refresh_from_db()
        self.assertEqual(order.txid, TXID)

    @override_settings(USDT_MODE='mainnet', USDT_ISSUER='merchant')
    def test_mainnet_allocates_one_card_and_refuses_transaction_reuse(self):
        first = USDTCheckout.objects.get(pk=self.quote('tron').json()['id'])
        other = USDTCheckout.objects.get(pk=self.quote('tron').json()['id'])
        self.queue(first)
        self.queue(other)
        with patch('recharge.usdt_chain.confirmed_payment', return_value=True):
            check_due_payments(timezone.now())
            check_due_payments(timezone.now())
        first.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(first.txid, TXID)
        self.assertIsNotNone(first.card_id)
        self.assertTrue(other.payment_mismatch)
        self.assertEqual(RedeemCard.objects.count(), 1)


@override_settings(APP_ORIGIN='https://shop.example.test')
class CardMailTemplateTests(SimpleTestCase):
    def test_real_card_delivery_escapes_product_name_and_includes_redemption_link(self):
        message = card_delivery(product_name='GPT <Plus>', order_id='order-preview', card_code='AR-SAMPLE',
                                test_only=False, version=CARD_TEMPLATE_VERSION)
        self.assertIn('GPT &lt;Plus&gt;', message['html'])
        self.assertIn('GPT <Plus>', message['text'])
        self.assertIn('href="https://shop.example.test/redeem"', message['html'])
        self.assertIn('https://shop.example.test/redeem', message['text'])
        self.assertNotIn('仅供测试', message['html'])
