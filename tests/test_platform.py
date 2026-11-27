import base64
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, OperationalError, close_old_connections, connections, transaction
from django.test import Client, RequestFactory, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from recharge import services
from recharge.models import AuditEvent, DailyExposure, OperatorSecurity, Order, Product, Purchase, RateBucket, Voucher
from recharge.security import Problem, decrypt, digest, encrypt, throttle, totp_code

PASSWORD = 'River!Lantern88-Copper'
TOTP_SECRET = base64.b32encode(b'01234567890123456789').decode()


@override_settings(ROOT_URLCONF='tests.legacy_urls', DATA_UPLOAD_MAX_MEMORY_SIZE=16384)
class PlatformTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.buyer = get_user_model().objects.create_user('friend', password=PASSWORD)
        cls.other = get_user_model().objects.create_user('other', password=PASSWORD)
        cls.operator = get_user_model().objects.create_user('operator', password=PASSWORD, is_staff=True)
        OperatorSecurity.objects.create(user=cls.operator, totp_encrypted=encrypt(TOTP_SECRET))
        cls.product = Product.objects.create(name='GPT 测试充值方案', platform='GPT',
            description='仅测试公开账号充值', sale_cents=9900)

    def setUp(self):
        self.client.force_login(self.buyer)

    def as_operator(self):
        self.client.force_login(self.operator)
        session = self.client.session
        session['operator_mfa_at'] = time.time()
        session.save()

    def post(self, path, data, client=None):
        return (client or self.client).post('/api/' + path, json.dumps(data), content_type='application/json')

    def purchase(self, user=None):
        return services.create_purchase(user or self.buyer, {'product_id':str(self.product.pk), 'request_key':str(uuid.uuid4())})

    def issue(self, purchase=None, reference=None):
        purchase = purchase or self.purchase()
        code = services.issue_voucher(self.operator, purchase.pk, {'payment_reference':reference or str(uuid.uuid4()),
            'received_cents':purchase.sale_cents, 'confirmed':True})
        return purchase, code

    def redemption(self, code, **extra):
        return {'code':code, 'account':'friend@example.com', 'acknowledged':True, 'request_key':str(uuid.uuid4()), **extra}

    def test_full_manual_fulfillment_and_profit(self):
        p, code = self.issue()
        order = services.redeem_voucher(self.buyer, self.redemption(code))
        order = services.transition_order(self.operator, order.pk, {'action':'start', 'version':0, 'confirmed':True})
        order = services.transition_order(self.operator, order.pk, {'action':'complete', 'version':1,
            'cost_cents':8000, 'reference':'platform-pay-001', 'confirmed':True})
        self.assertEqual(order.status, 'succeeded')
        self.as_operator()
        report = self.client.get('/api/ops/dashboard').json()['stats']
        self.assertEqual(report['profit_cents'], 1900)
        self.assertEqual(report['completed_sales_cents'], 9900)
        self.assertEqual(AuditEvent.objects.filter(object_id=str(order.pk)).count(), 3)

    def test_price_is_server_snapshot_and_ignores_tampering(self):
        result = self.post('purchases', {'product_id':str(self.product.pk), 'request_key':str(uuid.uuid4()), 'sale_cents':1})
        self.assertEqual(result.json()['purchase']['sale_cents'], 9900)
        self.product.sale_cents = 19900
        self.product.save()
        self.assertEqual(Purchase.objects.get().sale_cents, 9900)

    def test_unpaid_purchase_cannot_be_redeemed(self):
        p = self.purchase()
        self.assertEqual(p.status, 'unpaid')
        self.assertFalse(Voucher.objects.exists())
        self.assertEqual(self.post('redeem', self.redemption('AR-' + 'A' * 40)).status_code, 400)

    def test_receipt_required_and_exact_integer_amount(self):
        p = self.purchase()
        for amount in [9901, 1, 9900.0, True]:
            with self.assertRaises(Problem):
                services.issue_voucher(self.operator, p.pk, {'payment_reference':'receipt1', 'received_cents':amount, 'confirmed':True})
        with self.assertRaises(Problem):
            services.issue_voucher(self.operator, p.pk, {'payment_reference':'receipt1', 'received_cents':9900})
        self.assertFalse(Voucher.objects.exists())

    def test_duplicate_issue_cannot_generate_second_card(self):
        p, code = self.issue()
        with self.assertRaises(Problem):
            self.issue(p)
        self.assertEqual(Voucher.objects.count(), 1)

    def test_duplicate_receipt_rolls_back_new_voucher(self):
        self.issue(reference='same-receipt')
        p = self.purchase()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.issue(p, 'same-receipt')
        self.assertEqual(Voucher.objects.count(), 1)
        p.refresh_from_db()
        self.assertEqual(p.status, 'unpaid')

    def test_voucher_and_account_not_stored_in_plaintext(self):
        p, code = self.issue()
        voucher = Voucher.objects.get(purchase=p)
        self.assertNotIn(code, str(voucher.__dict__))
        self.assertEqual(voucher.digest, digest(code))
        order = services.redeem_voucher(self.buyer, self.redemption(code))
        self.assertNotIn('friend@example.com', order.account_encrypted)
        self.assertEqual(decrypt(order.account_encrypted), 'friend@example.com')
        self.assertNotIn(code, str(list(AuditEvent.objects.values())))
        self.assertNotIn('friend@example.com', str(list(AuditEvent.objects.values())))

    def test_stolen_voucher_is_bound_to_buyer(self):
        p, code = self.issue()
        with self.assertRaises(Problem):
            services.redeem_voucher(self.other, self.redemption(code))
        self.assertEqual(Voucher.objects.get(purchase=p).status, 'active')

    def test_same_voucher_cannot_create_second_order(self):
        _, code = self.issue()
        services.redeem_voucher(self.buyer, self.redemption(code))
        with self.assertRaises(Problem):
            services.redeem_voucher(self.buyer, self.redemption(code))
        self.assertEqual(Order.objects.count(), 1)

    def test_redemption_is_idempotent_but_bound_to_payload_and_user(self):
        _, code = self.issue()
        payload = self.redemption(code)
        first = services.redeem_voucher(self.buyer, payload)
        self.assertEqual(services.redeem_voucher(self.buyer, payload).pk, first.pk)
        with self.assertRaises(Problem):
            services.redeem_voucher(self.buyer, {**payload, 'account':'different-user'})
        with self.assertRaises(Problem):
            services.redeem_voucher(self.other, payload)
        self.assertEqual(Order.objects.count(), 1)

    def test_purchase_idempotency_and_outstanding_limit(self):
        payload = {'product_id':str(self.product.pk), 'request_key':str(uuid.uuid4())}
        first = services.create_purchase(self.buyer, payload)
        self.assertEqual(services.create_purchase(self.buyer, payload).pk, first.pk)
        with self.assertRaises(Problem):
            services.create_purchase(self.other, payload)
        for _ in range(4):
            self.purchase()
        with self.assertRaises(Problem):
            self.purchase()

    def test_expired_card_not_consumed(self):
        p, code = self.issue()
        Voucher.objects.filter(purchase=p).update(expires_at=timezone.now() - timedelta(seconds=1))
        with self.assertRaises(Problem):
            services.redeem_voucher(self.buyer, self.redemption(code))
        self.assertFalse(Order.objects.exists())

    def test_reissue_invalidates_old_code_and_preserves_expiry(self):
        p, code = self.issue()
        expiry = Voucher.objects.get(purchase=p).expires_at
        new = services.reissue_voucher(self.operator, p.pk, {'confirmed':True})
        self.assertNotEqual(code, new)
        self.assertEqual(Voucher.objects.get(purchase=p).expires_at, expiry)
        with self.assertRaises(Problem):
            services.redeem_voucher(self.buyer, self.redemption(code))
        services.redeem_voucher(self.buyer, self.redemption(new))
        with self.assertRaises(Problem):
            services.reissue_voucher(self.operator, p.pk, {'confirmed':True})

    @override_settings(DAILY_REDEEM_LIMIT_CENTS=10000)
    def test_global_daily_exposure_limit_and_rollback(self):
        _, code1 = self.issue()
        p2, code2 = self.issue()
        services.redeem_voucher(self.buyer, self.redemption(code1))
        with self.assertRaises(Problem):
            services.redeem_voucher(self.buyer, self.redemption(code2))
        self.assertEqual(DailyExposure.objects.get().redeemed_cents, 9900)
        self.assertEqual(Voucher.objects.get(purchase=p2).status, 'active')

    def test_cannot_skip_order_states_or_repeat_completion(self):
        _, code = self.issue()
        order = services.redeem_voucher(self.buyer, self.redemption(code))
        with self.assertRaises(Problem):
            services.transition_order(self.operator, order.pk, {'action':'complete', 'version':0})
        services.transition_order(self.operator, order.pk, {'action':'start', 'version':0, 'confirmed':True})
        with self.assertRaises(Problem):
            services.transition_order(self.operator, order.pk, {'action':'start', 'version':0, 'confirmed':True})
        services.transition_order(self.operator, order.pk, {'action':'complete', 'version':1,
            'cost_cents':9999, 'reference':'paid-once-only', 'confirmed':True})
        with self.assertRaises(Problem):
            services.transition_order(self.operator, order.pk, {'action':'complete', 'version':2,
                'cost_cents':9999, 'reference':'paid-twice-bad', 'confirmed':True})

    def test_refund_requires_actual_confirmation_and_receipt(self):
        _, code = self.issue()
        order = services.redeem_voucher(self.buyer, self.redemption(code))
        services.transition_order(self.operator, order.pk, {'action':'refund', 'version':0, 'note':'无法代充，确认没有扣款', 'confirmed':True})
        with self.assertRaises(Problem):
            services.transition_order(self.operator, order.pk, {'action':'confirm_refund', 'version':1, 'reference':'refund-real-1'})
        order.refresh_from_db()
        self.assertEqual(order.status, 'refund_pending')
        services.transition_order(self.operator, order.pk, {'action':'confirm_refund', 'version':1, 'reference':'refund-real-1', 'confirmed':True})
        order.refresh_from_db()
        self.assertEqual(order.voucher.purchase.status, 'refunded')
        self.assertEqual(order.voucher.purchase.refund_reference, 'refund-real-1')

    def test_unredeemed_refund_revokes_voucher(self):
        p, code = self.issue()
        services.close_purchase(self.operator, p.pk, {'confirmed':True, 'reference':'refund-unused-1'})
        with self.assertRaises(Problem):
            services.redeem_voucher(self.buyer, self.redemption(code))
        self.assertEqual(Voucher.objects.get(purchase=p).status, 'revoked')

    def test_redeemed_card_requires_order_refund_flow(self):
        p, code = self.issue()
        services.redeem_voucher(self.buyer, self.redemption(code))
        with self.assertRaises(Problem):
            services.close_purchase(self.operator, p.pk, {'confirmed':True, 'reference':'wrong-flow'})

    def test_other_users_cannot_view_orders_or_purchases(self):
        _, code = self.issue()
        services.redeem_voucher(self.buyer, self.redemption(code))
        self.client.force_login(self.other)
        self.assertEqual(self.client.get('/api/orders').json()['items'], [])
        self.assertEqual(self.client.get('/api/purchases').json()['items'], [])

    def test_operator_endpoints_deny_regular_and_anonymous_users(self):
        p = self.purchase()
        self.assertEqual(self.client.get('/api/ops/dashboard').status_code, 403)
        self.assertEqual(self.post(f'ops/purchases/{p.pk}/issue', {}).status_code, 403)
        self.assertEqual(self.post('ops/products', {}).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get('/api/orders').status_code, 401)
        self.assertEqual(self.client.get('/api/ops/dashboard').status_code, 401)

    def test_staff_cannot_access_ops_without_fresh_mfa(self):
        self.client.force_login(self.operator)
        self.assertEqual(self.client.get('/api/ops/dashboard').status_code, 401)
        self.as_operator()
        self.assertEqual(self.client.get('/api/ops/dashboard').status_code, 200)
        session = self.client.session
        session['operator_mfa_at'] = time.time() - (settings.OPERATOR_SESSION_SECONDS + 1)
        session.save()
        self.assertEqual(self.client.get('/api/ops/dashboard').status_code, 401)

    def test_operator_login_requires_totp_and_prevents_replay(self):
        self.client.logout()
        payload = {'username':'operator', 'password':PASSWORD}
        self.assertEqual(self.post('login', payload).status_code, 401)
        code = totp_code(TOTP_SECRET, int(time.time()) // 30)
        self.assertEqual(self.post('login', {**payload, 'totp':code}).status_code, 200)
        self.assertEqual(self.client.get('/api/ops/dashboard').status_code, 200)
        other_client = Client()
        self.assertEqual(self.post('login', {**payload, 'totp':code}, other_client).status_code, 401)

    def test_account_switch_clears_old_mfa_and_customer_data(self):
        self.as_operator()
        self.assertEqual(self.post('login', {'username':'friend','password':PASSWORD}).status_code, 200)
        self.assertNotIn('operator_mfa_at', self.client.session)
        self.assertEqual(self.client.get('/api/ops/dashboard').status_code, 403)

    def test_login_rate_limit_shared_across_sessions(self):
        self.client.logout()
        for _ in range(8):
            self.assertEqual(self.post('login', {'username':'friend','password':'incorrect'}).status_code, 401)
        self.assertEqual(self.post('login', {'username':'friend','password':PASSWORD}, Client()).status_code, 429)

    def test_rate_limit_not_bypassed_by_forwarded_for(self):
        self.client.logout()
        for n in range(8):
            response = self.client.post('/api/login', json.dumps({'username':'friend','password':'incorrect'}),
                content_type='application/json', HTTP_X_FORWARDED_FOR=f'10.0.0.{n}')
            self.assertEqual(response.status_code, 401)
        self.assertEqual(self.post('login', {'username':'friend','password':PASSWORD}).status_code, 429)

    def test_csrf_required_and_cross_origin_rejected(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.buyer)
        payload = {'product_id':str(self.product.pk), 'request_key':str(uuid.uuid4())}
        self.assertEqual(self.post('purchases', payload, client).status_code, 403)
        token = client.get('/api/session').json()['csrf']
        response = client.post('/api/purchases', json.dumps(payload), content_type='application/json',
            HTTP_X_CSRFTOKEN=token, HTTP_ORIGIN='https://attacker.example')
        self.assertEqual(response.status_code, 403)
        response = client.post('/api/purchases', json.dumps(payload), content_type='application/json', HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 200)

    def test_sensitive_response_headers_and_cookie_flags(self):
        response = self.client.get('/api/session')
        self.assertIn('no-store', response['Cache-Control'])
        self.assertIn("frame-ancestors 'none'", response['Content-Security-Policy'])
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
        self.assertTrue(response.cookies['csrftoken']['httponly'])
        self.assertEqual(response.cookies['csrftoken']['samesite'], 'Strict')

    def test_api_methods_content_type_and_size(self):
        self.assertEqual(self.client.get('/api/redeem').status_code, 405)
        self.assertEqual(self.client.post('/api/redeem', {'code':'x'}).status_code, 415)
        self.assertEqual(self.client.post('/api/redeem', '[]', content_type='application/json').status_code, 400)
        self.assertEqual(self.client.post('/api/redeem', '{invalid', content_type='application/json').status_code, 400)
        self.assertEqual(self.client.post('/api/redeem', json.dumps({'x':'a' * 17000}), content_type='application/json').status_code, 413)

    def test_rejects_links_control_chars_and_missing_consent(self):
        _, code = self.issue()
        for bad in ['https://example.com/session', 'id\nInjected', '<script>alert(1)</script>']:
            self.assertEqual(self.post('redeem', self.redemption(code, account=bad)).status_code, 400)
        self.assertEqual(self.post('redeem', self.redemption(code, acknowledged=False)).status_code, 400)
        self.assertFalse(Order.objects.exists())

    def test_inactive_product_hidden_and_unpurchasable(self):
        self.product.active = False
        self.product.save()
        self.assertEqual(self.client.get('/api/catalog').json()['items'], [])
        with self.assertRaises(Problem):
            self.purchase()

    def test_registration_validation_and_cannot_self_promote(self):
        self.client.logout()
        self.assertEqual(self.post('register', {'username':'new-friend','password':'123456789012'}).status_code, 400)
        response = self.post('register', {'username':'NEW-FRIEND','password':PASSWORD,'is_staff':True,'is_superuser':True})
        self.assertEqual(response.status_code, 200)
        user = get_user_model().objects.get(username='new-friend')
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertTrue(user.password.startswith('argon2$'))

    def test_password_whitespace_preserved(self):
        self.client.logout()
        password = ' ' + PASSWORD + ' '
        self.assertEqual(self.post('register', {'username':'space-friend', 'password':password}).status_code, 200)
        user = get_user_model().objects.get(username='space-friend')
        self.assertTrue(user.check_password(password))
        self.assertFalse(user.check_password(PASSWORD))

    def test_product_management_and_price_validation(self):
        self.as_operator()
        payload = {'name':'新服务','platform':'Claude','description':'人工确认可用的充值方案',
            'target_label':'账号 ID','target_help':'仅填写公开 ID','sale_cents':12345,'active':True}
        response = self.post('ops/products', payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['product']['sale_cents'], 12345)
        for invalid in [True, -1, 0, 9.5, settings_max() + 1]:
            self.assertEqual(self.post('ops/products', {**payload, 'sale_cents':invalid}).status_code, 400)

    def test_liveness_and_frontend(self):
        self.assertEqual(self.client.get('/healthz').json(), {'status':'ok'})
        response = self.client.get('/')
        self.assertContains(response, 'AgentRecharge')
        self.assertContains(response, '/static/app.js')

    def test_database_constraints_reject_invalid_financial_states(self):
        p = self.purchase()
        for fields in [{'status':'invented'}, {'sale_cents':0}, {'status':'issued'}, {'status':'refunded'}]:
            with self.assertRaises(IntegrityError), transaction.atomic():
                Purchase.objects.filter(pk=p.pk).update(**fields)

    def test_duplicate_fulfillment_receipt_rolls_back_completion(self):
        items = []
        for _ in range(2):
            _, code = self.issue()
            order = services.redeem_voucher(self.buyer, self.redemption(code))
            services.transition_order(self.operator, order.pk, {'action':'start', 'version':0, 'confirmed':True})
            items.append(order)
        payload = {'action':'complete','version':1,'cost_cents':8000,'reference':'same-platform-receipt','confirmed':True}
        services.transition_order(self.operator, items[0].pk, payload)
        with self.assertRaises(IntegrityError), transaction.atomic():
            services.transition_order(self.operator, items[1].pk, payload)
        items[1].refresh_from_db()
        self.assertEqual(items[1].status, 'processing')
        self.assertEqual(items[1].version, 1)
        self.assertEqual(Order.objects.filter(status='succeeded').count(), 1)

    def test_refund_receipt_cannot_be_reused_across_refund_flows(self):
        p1, _ = self.issue()
        services.close_purchase(self.operator, p1.pk, {'confirmed':True,'reference':'same-refund-receipt'})
        _, code = self.issue()
        order = services.redeem_voucher(self.buyer, self.redemption(code))
        services.transition_order(self.operator, order.pk, {'action':'refund','version':0,'note':'测试未扣款退款','confirmed':True})
        with self.assertRaises(IntegrityError), transaction.atomic():
            services.transition_order(self.operator, order.pk,
                {'action':'confirm_refund','version':1,'reference':'same-refund-receipt','confirmed':True})
        order.refresh_from_db()
        self.assertEqual(order.status, 'refund_pending')

    def test_proxy_client_ip_only_accepted_from_explicit_trusted_network(self):
        import ipaddress
        from recharge.views import ip
        request = RequestFactory().get('/', REMOTE_ADDR='203.0.113.1', HTTP_X_REAL_IP='192.0.2.3')
        with override_settings(TRUSTED_PROXY_NETWORKS=[ipaddress.ip_network('172.30.20.0/24')]):
            self.assertEqual(ip(request), '203.0.113.1')
            request.META['REMOTE_ADDR'] = '172.30.20.8'
            self.assertEqual(ip(request), '192.0.2.3')
            request.META['HTTP_X_REAL_IP'] = 'malformed'
            self.assertEqual(ip(request), '172.30.20.8')

    def test_totp_secret_encrypted_at_rest(self):
        profile = OperatorSecurity.objects.get(user=self.operator)
        self.assertNotIn(TOTP_SECRET, profile.totp_encrypted)
        self.assertEqual(decrypt(profile.totp_encrypted), TOTP_SECRET)

    def test_catalog_and_purchase_only_accept_gpt_claude(self):
        legacy = Product.objects.create(name='旧平台服务', platform='Other', sale_cents=9900)
        Product.objects.create(name='Claude 方案', platform='Claude', sale_cents=19900)
        items = self.client.get('/api/catalog').json()['items']
        self.assertEqual({p['platform'] for p in items}, {'GPT', 'Claude'})
        response = self.post('purchases', {'product_id':str(legacy.pk), 'request_key':str(uuid.uuid4())})
        self.assertEqual(response.status_code, 404)
        self.assertFalse(Purchase.objects.filter(product=legacy).exists())

    def test_operator_cannot_publish_another_platform(self):
        self.as_operator()
        payload = {'name':'其他平台','platform':'Other','description':'其他平台方案',
            'target_label':'账号','target_help':'核对账号','sale_cents':9900,'active':True}
        self.assertEqual(self.post('ops/products', payload).status_code, 400)
        payload['platform'] = 'ChatGPT'
        response = self.post('ops/products', payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['product']['platform'], 'GPT')

    def test_draft_can_omit_price_but_cannot_be_published_without_price(self):
        self.as_operator()
        payload = {'name':'待定 GPT 方案','platform':'GPT','description':'价格待确认',
            'target_label':'账号','target_help':'核对账号','sale_cents':None,'active':False}
        response = self.post('ops/products', payload)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()['product']['sale_cents'])
        self.assertEqual(self.post('ops/products', {**payload,'active':True}).status_code, 400)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Product.objects.filter(pk=response.json()['product']['id']).update(active=True)

    def test_selected_platform_must_match_voucher_without_consuming_it(self):
        p, code = self.issue()
        payload = self.redemption(code, platform='Claude')
        self.assertEqual(self.post('redeem', payload).status_code, 400)
        self.assertFalse(Order.objects.exists())
        self.assertEqual(Voucher.objects.get(purchase=p).status, 'active')
        result = self.post('redeem', {**payload, 'platform':'GPT'})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()['order']['platform'], 'GPT')
        self.assertEqual(self.post('redeem', payload).status_code, 400)

    def test_retired_product_preserves_existing_paid_voucher(self):
        p, code = self.issue()
        Product.objects.filter(pk=p.product_id).update(active=False)
        result = self.post('redeem', self.redemption(code, platform='GPT'))
        self.assertEqual(result.status_code, 200)


def settings_max():
    from django.conf import settings
    return settings.MAX_ORDER_CENTS


class ConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('concurrent-user', password=PASSWORD)
        self.operator = get_user_model().objects.create_user('concurrent-ops', password=PASSWORD, is_staff=True)
        product = Product.objects.create(name='并发测试服务', platform='GPT', description='测试', sale_cents=9900)
        purchase = services.create_purchase(self.user, {'product_id':str(product.pk),'request_key':str(uuid.uuid4())})
        self.code = services.issue_voucher(self.operator, purchase.pk,
            {'received_cents':9900, 'payment_reference':'concurrency-receipt', 'confirmed':True})

    def test_concurrent_redemption_creates_exactly_one_order(self):
        barrier = Barrier(2)
        user_id, code = self.user.pk, self.code

        def attempt(_):
            close_old_connections()
            try:
                user = get_user_model().objects.get(pk=user_id)
                barrier.wait(timeout=10)
                services.redeem_voucher(user, {'code':code,'account':'same-account','acknowledged':True,'request_key':str(uuid.uuid4())})
                return 'created'
            except (Problem, OperationalError):
                return 'rejected'
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, range(2)))
        self.assertEqual(results.count('created'), 1)
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(DailyExposure.objects.get().redeemed_cents, 9900)
        self.assertEqual(Voucher.objects.get().status, 'redeemed')


class SessionRedemptionTests(PlatformTests):
    """会话代充：格式校验、加密存储、导出审计与终态擦除。"""

    def claude_purchase_and_code(self):
        product = Product.objects.create(name='Claude 测试方案', platform='Claude', description='仅测试',
                                         sale_cents=5000)
        purchase = services.create_purchase(self.buyer, {'product_id': str(product.pk),
                                                         'request_key': str(uuid.uuid4())})
        code = services.issue_voucher(self.operator, purchase.pk, {
            'payment_reference': str(uuid.uuid4()), 'received_cents': purchase.sale_cents, 'confirmed': True})
        return code

    def test_redeem_stores_session_encrypted(self):
        _, code = self.issue()
        order = services.redeem_voucher(self.buyer, self.redemption(code, platform='GPT',
                                                                     session='a' * 120, session_consent=True))
        self.assertNotIn('a' * 120, order.session_encrypted)
        self.assertEqual(decrypt(order.session_encrypted), 'a' * 120)

    def test_redeem_requires_consent(self):
        _, code = self.issue()
        with self.assertRaisesMessage(Problem, '同意'):
            services.redeem_voucher(self.buyer, self.redemption(code, platform='GPT', session='a' * 120))

    def test_redeem_rejects_bad_format(self):
        _, code = self.issue()
        with self.assertRaisesMessage(Problem, '格式不正确'):
            services.redeem_voucher(self.buyer, self.redemption(code, platform='GPT', session='too-short',
                                                                session_consent=True))

    def test_claude_session_format(self):
        code = self.claude_purchase_and_code()
        key = 'sk-ant-sid01-' + 'a' * 64
        order = services.redeem_voucher(self.buyer, self.redemption(code, platform='Claude',
                                                                     session=key, session_consent=True))
        self.assertEqual(decrypt(order.session_encrypted), key)

    def test_wipe_on_complete(self):
        _, code = self.issue()
        order = services.redeem_voucher(self.buyer, self.redemption(code, platform='GPT',
                                                                     session='a' * 120, session_consent=True))
        order = services.transition_order(self.operator, order.pk,
                                          {'action': 'start', 'version': 0, 'confirmed': True})
        order = services.transition_order(self.operator, order.pk,
                                          {'action': 'complete', 'version': 1, 'confirmed': True,
                                           'cost_cents': 5000, 'reference': str(uuid.uuid4())})
        self.assertEqual(order.session_encrypted, '')

    def test_wipe_on_refund(self):
        _, code = self.issue()
        order = services.redeem_voucher(self.buyer, self.redemption(code, platform='GPT',
                                                                     session='a' * 120, session_consent=True))
        order = services.transition_order(self.operator, order.pk,
                                          {'action': 'refund', 'version': 0, 'confirmed': True, 'note': '无法充值'})
        order = services.transition_order(self.operator, order.pk,
                                          {'action': 'confirm_refund', 'version': 1, 'confirmed': True,
                                           'reference': str(uuid.uuid4())})
        self.assertEqual(order.session_encrypted, '')

    def test_export_requires_login(self):
        _, code = self.issue()
        order = services.redeem_voucher(self.buyer, self.redemption(code, platform='GPT',
                                                                     session='a' * 120, session_consent=True))
        self.client.logout()
        response = self.client.get(f'/api/ops/orders/{order.pk}/session')
        self.assertEqual(response.status_code, 401)

    def test_export_requires_operator_mfa(self):
        _, code = self.issue()
        order = services.redeem_voucher(self.buyer, self.redemption(code, platform='GPT',
                                                                     session='a' * 120, session_consent=True))
        self.client.force_login(self.operator)
        response = self.client.get(f'/api/ops/orders/{order.pk}/session')
        self.assertEqual(response.status_code, 401)

    def test_export_returns_cookie_and_audits(self):
        _, code = self.issue()
        order = services.redeem_voucher(self.buyer, self.redemption(code, platform='GPT',
                                                                     session='a' * 120, session_consent=True))
        self.as_operator()
        response = self.client.get(f'/api/ops/orders/{order.pk}/session')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['platform'], 'GPT')
        self.assertEqual(data['cookies'][0]['name'], '__Secure-next-auth.session-token')
        self.assertEqual(data['cookies'][0]['value'], 'a' * 120)
        self.assertIn('attachment', response['Content-Disposition'])
        self.assertTrue(AuditEvent.objects.filter(action='order.session_exported').exists())
        order.refresh_from_db()
        self.assertIsNotNone(order.session_exported_at)

    def test_export_after_wipe_is_unavailable(self):
        _, code = self.issue()
        order = services.redeem_voucher(self.buyer, self.redemption(code, platform='GPT',
                                                                     session='a' * 120, session_consent=True))
        order = services.transition_order(self.operator, order.pk,
                                          {'action': 'start', 'version': 0, 'confirmed': True})
        order = services.transition_order(self.operator, order.pk,
                                          {'action': 'complete', 'version': 1, 'confirmed': True,
                                           'cost_cents': 5000, 'reference': str(uuid.uuid4())})
        self.as_operator()
        response = self.client.get(f'/api/ops/orders/{order.pk}/session')
        self.assertEqual(response.status_code, 404)
