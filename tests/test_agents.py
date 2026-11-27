import json
import secrets
import time
import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.utils import timezone

from recharge import card_vault
from recharge.models import Agent, AgentInvite, PaymentCard, Product, RedeemCard, RedemptionOrder
from recharge.security import Problem, digest, encrypt


def make_order(operator, agent=None, country='PH'):
    card = RedeemCard.objects.create(
        issued_by=operator, agent=agent, issue_key=uuid.uuid4(),
        code_digest=digest('agent-order-' + uuid.uuid4().hex), hint='ABC123',
        plan='ChatGPT Plus', face_cents=110000,
        expires_at=timezone.now() + timedelta(days=30))
    return RedemptionOrder.objects.create(
        card=card, agent=agent, request_key=uuid.uuid4(),
        email_encrypted=encrypt('customer@example.test'),
        identity_digest=digest('identity-' + uuid.uuid4().hex),
        session_encrypted=encrypt('{}'),
        credential_expires_at=timezone.now() + timedelta(hours=1),
        login_mode='cookie', plan_type='plus', session_regions={'country': country})


def card_payload(number='4242424242424242', label='PH 卡'):
    return {
        'label': label, 'number': number, 'exp_month': 12, 'exp_year': 2035,
        'cvv': '123', 'holder': 'Agent Holder', 'billing_country': 'PH',
        'line1': '1 Test Street', 'city': 'Manila', 'state': 'Metro Manila',
        'postal': '1000', 'currency': 'PHP', 'balance_cents': 50000,
    }


class AgentPortalTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.operator = get_user_model().objects.create_user('agent-operator', is_staff=True)
        cls.agent_user = get_user_model().objects.create_user('agent-one', password='agent-pass-123')
        cls.agent = Agent.objects.create(user=cls.agent_user, name='马尼拉代理')

    def setUp(self):
        self.client.force_login(self.agent_user)

    def post(self, path, data, client=None):
        return (client or self.client).post(
            path, json.dumps(data), content_type='application/json')

    def test_agent_only_sees_own_cards_and_pools_are_isolated(self):
        own = self.post('/api/agent/cards', card_payload())
        self.assertEqual(own.status_code, 200, own.content)
        own_id = own.json()['card']['id']
        main = card_vault.create_card(self.operator, card_payload('5555555555554444', '主站卡'))
        self.assertIsNone(main.agent_id)
        listing = self.client.get('/api/agent/cards').json()
        self.assertEqual([item['id'] for item in listing['items']], [own_id])
        self.assertEqual(listing['stats']['available'], 1)

        agent_order = make_order(self.operator, self.agent)
        main_order = make_order(self.operator)
        # Agent card cannot be used for a main-site order.
        with self.assertRaisesMessage(Problem, '其他卡池'):
            card_vault.reserve_card(self.operator, own_id, {'order_id': str(main_order.pk)})
        # Main-site card cannot be used for an agent order.
        with self.assertRaisesMessage(Problem, '其他卡池'):
            card_vault.reserve_card(self.operator, main.pk, {'order_id': str(agent_order.pk)})
        card_vault.reserve_card(self.operator, own_id, {'order_id': str(agent_order.pk)})
        PaymentCard.objects.get(pk=own_id).refresh_from_db()
        self.assertEqual(PaymentCard.objects.get(pk=own_id).order_id, agent_order.pk)

    def test_agent_generates_cards_and_only_sees_own_orders(self):
        result = self.post('/api/agent/redeem-cards', {
            'request_key': str(uuid.uuid4()), 'plan': 'ChatGPT Plus',
            'face_cents': 110000, 'valid_days': 30,
        })
        self.assertEqual(result.status_code, 200, result.content)
        payload = result.json()
        self.assertTrue(payload['code'].startswith('AR-'))
        card = RedeemCard.objects.get(pk=payload['card']['id'])
        self.assertEqual(card.agent_id, self.agent.pk)
        self.assertEqual(card.issued_by_id, self.agent_user.pk)

        own_order = make_order(self.operator, self.agent)
        main_order = make_order(self.operator)
        orders = self.client.get('/api/agent/orders').json()
        self.assertEqual([item['id'] for item in orders['items']], [str(own_order.pk)])
        self.assertNotEqual(orders['items'][0]['id'], str(main_order.pk))
        self.assertIn('***@', orders['items'][0]['email_masked'])
        self.assertNotIn('cost_cents', orders['items'][0])

        other = RedeemCard.objects.create(
            issued_by=self.operator, issue_key=uuid.uuid4(),
            code_digest=digest('other-' + uuid.uuid4().hex), hint='ZZZ999',
            plan='主站卡密', face_cents=30000,
            expires_at=timezone.now() + timedelta(days=30))
        self.assertEqual(self.post(f'/api/agent/redeem-cards/{other.pk}/revoke', {}).status_code, 404)
        self.assertEqual(self.post(f"/api/agent/redeem-cards/{payload['card']['id']}/revoke", {}).status_code, 200)
        card.refresh_from_db()
        self.assertEqual(card.status, 'revoked')

    def test_marking_a_card_used_also_enforces_pool_isolation(self):
        agent_card = card_vault.create_card(self.agent_user, card_payload(), agent=self.agent)
        own_order = make_order(self.operator, self.agent)
        main_order = make_order(self.operator)
        with self.assertRaisesMessage(Problem, '其他卡池'):
            card_vault.mark_used(self.operator, agent_card.pk, {
                'confirmed': True, 'order_id': str(main_order.pk)})

        main_card = card_vault.create_card(self.operator, card_payload('5555555555554444', '主站卡'))
        with self.assertRaisesMessage(Problem, '其他卡池'):
            card_vault.mark_used(self.operator, main_card.pk, {
                'confirmed': True, 'order_id': str(own_order.pk)})

        used = card_vault.mark_used(self.operator, agent_card.pk, {
            'confirmed': True, 'order_id': str(own_order.pk)})
        self.assertEqual(used.order_id, own_order.pk)
        self.assertIsNotNone(used.used_at)

    def test_redeem_options_list_gpt_products_and_prices(self):
        Product.objects.create(name='ChatGPT Plus 1 个月', platform='GPT', description='测试方案',
                               sale_cents=110000, active=True)
        Product.objects.create(name='Claude Pro 1 个月', platform='Claude', description='其他平台',
                               sale_cents=90000, active=True)
        Product.objects.create(name='ChatGPT 已下架方案', platform='GPT', description='已下架',
                               sale_cents=50000, active=False)
        payload = self.client.get('/api/agent/redeem-cards').json()
        self.assertEqual([(item['name'], item['sale_cents']) for item in payload['products']],
                         [('ChatGPT Plus 1 个月', 110000)])

    def test_guest_card_payload_hides_the_issuing_agent(self):
        raw = 'AR-' + secrets.token_hex(20).upper()
        RedeemCard.objects.create(
            issued_by=self.agent_user, agent=self.agent, issue_key=uuid.uuid4(),
            code_digest=digest(raw), hint=raw[-6:], plan='ChatGPT Plus',
            face_cents=110000, expires_at=timezone.now() + timedelta(days=30))
        self.client.logout()
        response = self.post('/api/redemption/verify', {'code': raw})
        self.assertEqual(response.status_code, 200, response.content)
        card = response.json()['card']
        self.assertEqual(card['hint'], raw[-6:])
        self.assertNotIn('agent_id', card)
        self.assertNotIn('agent_name', card)

    def test_agent_pages_render(self):
        self.assertEqual(self.client.get('/agent').status_code, 200)

    def test_agent_cannot_call_staff_endpoints(self):
        self.assertEqual(self.client.get('/api/ops/agents').status_code, 403)
        self.assertEqual(self.client.get('/api/ops/payment-cards').status_code, 403)


class AgentInviteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.operator = get_user_model().objects.create_user('invite-operator', is_staff=True)

    def post(self, path, data, client=None):
        return (client or self.client).post(
            path, json.dumps(data), content_type='application/json')

    def test_invite_join_creates_agent_account_and_logs_in(self):
        token = 'test-invite-token-0123456789'
        AgentInvite.objects.create(
            token_digest=digest(token), label='测试代理', created_by=self.operator,
            expires_at=timezone.now() + timedelta(days=7))
        self.assertEqual(self.client.get(f'/agent/join/{token}').status_code, 200)
        response = self.post('/api/agent/join', {
            'token': token, 'username': 'new-agent', 'password': 'new-agent-pass-123',
            'name': '新代理', 'contact': '@newagent',
        })
        self.assertEqual(response.status_code, 200, response.content)
        agent = Agent.objects.get(user__username='new-agent')
        self.assertEqual(agent.name, '新代理')
        self.assertFalse(agent.user.is_staff)
        invite = AgentInvite.objects.get(token_digest=digest(token))
        self.assertIsNotNone(invite.used_at)
        self.assertEqual(invite.used_by_id, agent.pk)
        session = self.client.get('/api/agent/session').json()
        self.assertEqual(session['agent']['username'], 'new-agent')
        # The invite is single-use.
        self.client.logout()
        self.assertEqual(self.post('/api/agent/join', {
            'token': token, 'username': 'second-agent',
            'password': 'second-agent-pass-123', 'name': '第二代理',
        }).status_code, 404)

    def test_only_staff_with_fresh_mfa_can_manage_agents(self):
        self.assertEqual(self.client.get('/api/ops/agents').status_code, 401)
        self.client.force_login(self.operator)
        self.assertEqual(self.client.get('/api/ops/agents').status_code, 401)
        session = self.client.session
        session['operator_mfa_at'] = time.time()
        session.save()
        created = self.post('/api/ops/agents/invites', {'label': '渠道 A', 'valid_days': 7})
        self.assertEqual(created.status_code, 200, created.content)
        self.assertTrue(created.json()['invite']['path'].startswith('/agent/join/'))
        listing = self.client.get('/api/ops/agents').json()
        self.assertEqual(listing['stats']['invites'], 1)
        self.assertEqual(self.client.get('/admin/agents').status_code, 200)

        user = get_user_model().objects.create_user('suspend-me', password='suspend-pass-123')
        agent = Agent.objects.create(user=user, name='待停用代理')
        self.assertEqual(self.post(f'/api/ops/agents/{agent.pk}/status', {'action': 'suspend'}).status_code, 200)
        suspend_client = self.client_class()
        suspend_client.force_login(user)
        self.assertEqual(suspend_client.get('/api/agent/session').json()['agent'], None)
        suspended = self.post('/api/agent/cards', card_payload(), client=suspend_client)
        self.assertEqual(suspended.status_code, 403)

    def test_login_requires_csrf_and_accepts_the_header_used_by_the_page(self):
        user = get_user_model().objects.create_user(
            'csrf-agent', password='csrf-agent-pass-123')
        Agent.objects.create(user=user, name='CSRF 代理')
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.get('/agent').status_code, 200)
        csrf = client.cookies['csrftoken'].value
        payload = json.dumps({'username': 'csrf-agent', 'password': 'csrf-agent-pass-123'})
        self.assertEqual(client.post(
            '/api/agent/login', payload, content_type='application/json').status_code, 403)
        response = client.post('/api/agent/login', payload, content_type='application/json',
                               HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['agent']['username'], 'csrf-agent')

    def test_suspended_agent_cannot_login(self):
        user = get_user_model().objects.create_user('suspended-agent', password='suspended-pass-123')
        Agent.objects.create(user=user, name='停用代理', status=Agent.Status.SUSPENDED)
        response = self.post('/api/agent/login', {
            'username': 'suspended-agent', 'password': 'suspended-pass-123'})
        self.assertEqual(response.status_code, 401)
