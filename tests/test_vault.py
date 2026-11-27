import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from recharge import card_vault, proxy_pool
from recharge.models import PaymentCard, ProxyEndpoint, RedeemCard, RedemptionOrder
from recharge.security import Problem, digest, encrypt


class VaultTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.operator = get_user_model().objects.create_user('vault-operator', is_staff=True)

    def order(self, country='PH'):
        card = RedeemCard.objects.create(
            issued_by=self.operator, issue_key=uuid.uuid4(),
            code_digest=digest('vault-card-' + uuid.uuid4().hex), hint='ABC123',
            plan='ChatGPT Go', face_cents=30000,
            expires_at=timezone.now() + timedelta(days=30))
        return RedemptionOrder.objects.create(
            card=card, request_key=uuid.uuid4(),
            email_encrypted=encrypt('friend@example.test'),
            identity_digest=digest('identity-' + uuid.uuid4().hex),
            session_encrypted=encrypt('{}'),
            credential_expires_at=timezone.now() + timedelta(hours=1),
            login_mode='cookie', plan_type='plus',
            session_regions={'country': country})

    def create_card(self, number='4242424242424242', country='PH'):
        return card_vault.create_card(self.operator, {
            'label': 'PH 虚拟卡', 'number': number, 'exp_month': 12, 'exp_year': 2035,
            'cvv': '123', 'holder': 'Test Holder', 'billing_country': country,
            'line1': '1 Test Street', 'city': 'Manila', 'state': 'Metro Manila',
            'postal': '1000', 'currency': 'PHP', 'balance_cents': 50000,
        })


class PaymentCardTests(VaultTestCase):
    def test_card_is_reserved_for_one_order_and_wiped_after_use(self):
        order = self.order()
        card = self.create_card()
        self.assertEqual(card.brand, 'visa')
        self.assertEqual(card.last4, '4242')
        card_vault.reserve_card(self.operator, card.pk, {'order_id': str(order.pk)})
        card.refresh_from_db()
        self.assertEqual(card.status, PaymentCard.State.RESERVED)
        self.assertEqual(card.order_id, order.pk)
        with self.assertRaises(Problem):
            card_vault.reserve_card(self.operator, card.pk, {'order_id': str(order.pk)})
        card_vault.mark_used(self.operator, card.pk, {
            'confirmed': True, 'charged_cents': 30000, 'reference': 'bank-ref-1234'})
        card.refresh_from_db()
        self.assertEqual(card.status, PaymentCard.State.USED)
        self.assertEqual(card.last4, '4242')
        self.assertEqual(card.charged_cents, 30000)
        self.assertEqual(card.charge_reference, 'bank-ref-1234')
        self.assertIsNotNone(card.used_at)
        self.assertIsNotNone(card.secrets_wiped_at)
        self.assertEqual(card.number_encrypted, '')
        self.assertEqual(card.cvv_encrypted, '')
        self.assertEqual(card.holder_encrypted, '')
        self.assertEqual(card.billing_encrypted, '')
        self.assertFalse(card.has_number)
        self.assertFalse(card.has_cvv)
        with self.assertRaises(Problem):
            card_vault.reveal_card(self.operator, card.pk)

    def test_card_country_must_match_the_session_country(self):
        order = self.order(country='PH')
        card = self.create_card(country='US')
        with self.assertRaisesMessage(Problem, '与会话国'):
            card_vault.reserve_card(self.operator, card.pk, {'order_id': str(order.pk)})
        card.refresh_from_db()
        self.assertEqual(card.status, PaymentCard.State.AVAILABLE)

    def test_duplicate_card_number_is_rejected(self):
        self.create_card()
        with self.assertRaisesMessage(Problem, '不能重复录入'):
            self.create_card()

    def test_used_card_cannot_be_marked_used_again(self):
        order = self.order()
        card = self.create_card()
        card_vault.reserve_card(self.operator, card.pk, {'order_id': str(order.pk)})
        card_vault.mark_used(self.operator, card.pk, {'confirmed': True})
        with self.assertRaisesMessage(Problem, '不能重复使用'):
            card_vault.mark_used(self.operator, card.pk, {'confirmed': True})

    def test_only_unused_cards_can_be_edited_or_disabled(self):
        order = self.order()
        card = self.create_card()
        card_vault.reserve_card(self.operator, card.pk, {'order_id': str(order.pk)})
        with self.assertRaises(Problem):
            card_vault.update_card(self.operator, card.pk, {'label': '改名'})
        with self.assertRaises(Problem):
            card_vault.set_active(self.operator, card.pk, False)


class ProxyPoolTests(VaultTestCase):
    def proxy(self, country='PH', concurrency=1):
        return proxy_pool.create_proxy(self.operator, {
            'label': 'PH 住宅代理', 'protocol': 'http', 'host': 'proxy.example.test',
            'port': 8080, 'username': 'proxy-user', 'password': 'proxy-secret',
            'country': country, 'city': 'Manila', 'provider': 'Synthetic',
            'max_concurrency': concurrency,
        })

    def test_order_leases_a_matching_proxy_and_releases_it(self):
        order = self.order(country='PH')
        proxy = self.proxy(country='PH')
        leased = proxy_pool.assign_proxy(self.operator, order)
        self.assertEqual(leased.pk, proxy.pk)
        order.refresh_from_db()
        self.assertEqual(order.proxy_id, proxy.pk)
        self.assertEqual(proxy_pool.active_lease_count(proxy), 1)
        self.assertEqual(proxy_pool.proxy_job(proxy)['password'], 'proxy-secret')
        proxy_pool.release_proxy(order, outcome='ok')
        self.assertEqual(proxy_pool.active_lease_count(proxy), 0)
        self.assertEqual(order.proxy_leases.get().outcome, 'ok')

    def test_full_proxy_rejects_a_second_concurrent_order(self):
        first, second = self.order(), self.order()
        proxy = self.proxy(concurrency=1)
        proxy_pool.assign_proxy(self.operator, first)
        with self.assertRaisesMessage(Problem, '没有可用'):
            proxy_pool.assign_proxy(self.operator, second)
        self.assertEqual(proxy_pool.active_lease_count(proxy), 1)

    def test_country_without_proxy_is_reported(self):
        order = self.order(country='PH')
        self.proxy(country='US')
        with self.assertRaisesMessage(Problem, 'PH 代理'):
            proxy_pool.assign_proxy(self.operator, order)

    def test_socks5_proxy_rejects_credentials(self):
        with self.assertRaisesMessage(Problem, 'SOCKS5'):
            proxy_pool.create_proxy(self.operator, {
                'label': 'SOCKS 代理', 'protocol': 'socks5', 'host': 'proxy.example.test',
                'port': 1080, 'username': 'proxy-user', 'password': 'proxy-secret',
                'country': 'PH', 'max_concurrency': 1,
            })

    def test_proxy_credentials_are_encrypted_at_rest(self):
        proxy = self.proxy()
        self.assertTrue(proxy.username_encrypted)
        self.assertTrue(proxy.password_encrypted)
        self.assertNotIn('proxy-user', proxy.username_encrypted)
        self.assertNotIn('proxy-secret', proxy.password_encrypted)
