import time
from ipaddress import ip_network

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from recharge.models import AuditEvent, BlockedIP


@override_settings(TRUSTED_PROXY_NETWORKS=[ip_network('172.30.20.0/24')])
class IPBlockTests(TestCase):
    route = '/api/ops/ip-blocks'
    address = '203.0.113.9'

    @classmethod
    def setUpTestData(cls):
        cls.operator = get_user_model().objects.create_user('ip-operator', is_staff=True)

    def change(self, client, action, address=None, **headers):
        return client.post(
            self.route,
            {'action': action, 'address': address or self.address, 'reason': '异常核销'},
            content_type='application/json',
            **headers,
        )

    def operator_client(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.operator)
        session = client.session
        session['operator_mfa_at'] = time.time()
        session.save()
        return client

    def test_admin_can_block_and_unblock_once_with_audit_history(self):
        operator = self.operator_client()
        csrf = operator.get('/api/session').json()['csrf']
        for _ in range(2):
            self.assertEqual(self.change(operator, 'block', '::ffff:' + self.address,
                                         HTTP_X_CSRFTOKEN=csrf).status_code, 200)
        self.assertEqual(operator.get(self.route).json()['items'][0]['address'], self.address)
        self.assertEqual(BlockedIP.objects.count(), 1)
        response = self.client.post('/api/redemption/verify', REMOTE_ADDR=self.address)
        self.assertEqual(response.status_code, 403)
        self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(self.client.get('/api/session', REMOTE_ADDR=self.address).status_code, 200)
        self.assertEqual(self.change(operator, 'unblock', HTTP_X_CSRFTOKEN=csrf).status_code, 200)
        self.assertEqual(self.client.get('/', REMOTE_ADDR=self.address).status_code, 200)
        self.assertEqual(AuditEvent.objects.filter(action='ip.blocked').count(), 1)
        self.assertEqual(AuditEvent.objects.filter(action='ip.unblocked').count(), 1)

    def test_forwarded_address_is_used_only_from_trusted_proxy(self):
        BlockedIP.objects.create(address=self.address, reason='异常核销')
        self.assertEqual(self.client.get('/', REMOTE_ADDR='172.30.20.3',
                                         HTTP_X_REAL_IP=self.address).status_code, 403)
        self.assertEqual(self.client.get('/', REMOTE_ADDR='::ffff:' + self.address,
                                         HTTP_X_REAL_IP='203.0.113.10').status_code, 403)
        self.assertEqual(self.client.get('/', REMOTE_ADDR='203.0.113.10',
                                         HTTP_X_REAL_IP=self.address).status_code, 200)
        self.assertEqual(self.client.get('/', REMOTE_ADDR='unknown').status_code, 200)

    def test_requires_admin_mfa_and_csrf_and_rejects_proxy_or_current_ip(self):
        self.assertEqual(self.change(self.client, 'block').status_code, 401)
        operator = self.operator_client()
        self.assertEqual(self.change(operator, 'block').status_code, 403)
        csrf = operator.get('/api/session').json()['csrf']
        for address in ('172.30.20.3', '127.0.0.1', 'fe80::1%eth0'):
            self.assertEqual(self.change(operator, 'block', address, HTTP_X_CSRFTOKEN=csrf).status_code, 400)
        session = operator.session
        session['operator_mfa_at'] = 0
        session.save()
        self.assertEqual(self.change(operator, 'block', HTTP_X_CSRFTOKEN=csrf).status_code, 401)
        self.assertFalse(BlockedIP.objects.exists())
