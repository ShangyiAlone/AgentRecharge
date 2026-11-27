import base64
import json
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import OperationalError, connections, transaction, IntegrityError
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from recharge import redemption as svc
from recharge.address_source import API_URL, fetch_oregon_address
from recharge.geoip import lookup_ip
from recharge.models import AuditEvent, BrowserAgent, BrowserPairing, Product, RedeemCard, RedemptionOrder
from recharge.security import Problem, decrypt, digest, encrypt, totp_code
from scripts.fulfillment_browser import Api, open_order, verified_identity, verify_access_token

PASSWORD = 'River!Lantern88-Copper'
TOTP_SECRET = base64.b32encode(b'01234567890123456789').decode()


def example_session(cookie=True):
    data = {'user': {'email': 'friend@example.com'}, 'account': {'id': 'b6c87da6-71e8-4fe3-a0fb-3753f145edc1', 'planType':'free'},
        'accessToken':'example-access-token-'+'a'*80, 'expires':(timezone.now()+timedelta(hours=12)).isoformat(),
        'WARNING_BANNER':'untrusted content', 'url':'https://untrusted.invalid/do-not-fetch', 'features':{'irrelevant':True}}
    if cookie:
        data['sessionToken']='example-session-cookie-'+'b'*100
    return data


class GuestTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from recharge.models import OperatorSecurity
        cls.operator=get_user_model().objects.create_user('operator',password=PASSWORD,is_staff=True)
        cls.other=get_user_model().objects.create_user('otheroperator',password=PASSWORD,is_staff=True)
        cls.regular=get_user_model().objects.create_user('ordinary',password=PASSWORD)
        OperatorSecurity.objects.create(user=cls.operator,totp_encrypted=encrypt(TOTP_SECRET))

    def post(self,path,data=None,client=None,token=None):
        headers={} if token is None else {'HTTP_X_AGENT_TOKEN':token}
        return (client or self.client).post('/api/'+path,json.dumps(data or {}),content_type='application/json',**headers)

    def get(self,path,client=None,token=None):
        headers={} if token is None else {'HTTP_X_AGENT_TOKEN':token}
        return (client or self.client).get('/api/'+path,**headers)

    def ops_client(self,user=None):
        client=Client();client.force_login(user or self.operator)
        s=client.session;s['operator_mfa_at']=time.time();s.save()
        return client

    def card(self):
        return svc.generate_card(self.operator,{'plan':'GPT Plus 测试月卡','face_cents':9900,'request_key':str(uuid.uuid4())})

    def payload(self,cookie=True):
        return {'session_json':json.dumps(example_session(cookie)), 'request_key':str(uuid.uuid4()), 'consent':True}

    def create_order(self,cookie=True):
        card,code=self.card()
        self.post('redemption/verify',{'code':code})
        payload=self.payload(cookie)
        response=self.post('redemption/submit',payload)
        self.assertEqual(response.status_code,200,response.content)
        return RedemptionOrder.objects.get(pk=response.json()['order']['id']),payload

    def pair(self,client):
        pairing=self.post('ops/browser/pair/start',{},client).json()
        self.assertEqual(self.post('ops/browser/pair/approve',{'pair_id':pairing['pair_id']},client).status_code,200)
        delivered=self.post('ops/browser/pair/wait',{'pair_id':pairing['pair_id']},client).json()
        self.assertEqual(delivered['status'],'approved')
        return delivered['agent_id'],delivered['token']

    def launch_payload(self,order):
        return {'version':order.version,'request_key':str(uuid.uuid4())}

    def test_user_page_has_no_registration_or_navigation(self):
        r=self.client.get('/redeem')
        self.assertEqual(r.status_code,200)
        self.assertNotContains(r,'登录 / 注册')
        self.assertNotContains(r,'<nav')
        for path in ['register','login','purchases','catalog','orders','redeem']:
            self.assertEqual(self.post(path,{}).status_code,404)

    def test_public_state_has_no_order_before_redeeming(self):
        self.assertEqual(self.client.get('/api/redemption/state').json(),{})
        self.assertIn('csrf',self.client.get('/api/session').json())

    def test_session_regions_are_recorded_only_for_admin_display(self):
        legacy, _ = self.create_order()
        operator = self.ops_client()
        self.assertEqual(operator.get(f'/api/ops/orders/{legacy.pk}').json()['order']['session_regions'], {})

        _, code = self.card()
        self.post('redemption/verify', {'code': code})
        regions = {'country': 'PH', 'region': 'Metro Manila', 'area': 'Manila',
                   'ip': '61.245.11.124', 'ua': 'Example Browser/1.0'}
        session = example_session() | regions | {'country': ' PH ', 'ip': ' 61.245.11.124 ', 'area': ' Manila '}
        payload = self.payload() | {'session_json': json.dumps(session)}
        response = self.post('redemption/submit', payload)
        self.assertEqual(response.status_code, 200)
        order = response.json()['order']
        self.assertNotIn('session_regions', order)
        self.assertNotIn('session_regions', self.client.get('/api/redemption/state').json()['order'])
        detail = operator.get(f"/api/ops/orders/{order['id']}").json()['order']
        self.assertEqual(detail['session_regions'], regions)
        stored_order = RedemptionOrder.objects.get(pk=order['id'])
        self.assertNotIn('session_regions', json.loads(decrypt(stored_order.session_encrypted)))

    def test_malformed_session_regions_are_ignored(self):
        session = example_session() | {'country': {}, 'region': 'A' * 81, 'area': 'Metro\x00Manila',
                                       'ip': '999.999.1.1', 'ua': 12345}
        self.assertEqual(svc.parse_session(json.dumps(session))['session_regions'], {})
        session = example_session() | {'ip': 'not-an-ip', 'ua': 'x' * 201}
        self.assertEqual(svc.parse_session(json.dumps(session))['session_regions'], {})
        session = example_session() | {'ip': ' 61.245.11.124 ', 'ua': 'Bad\x0bUA'}
        self.assertEqual(svc.parse_session(json.dumps(session))['session_regions'], {'ip': '61.245.11.124'})

    def test_statsig_context_provides_session_regions(self):
        context = {'locale': 'en-US', 'userAgent': 'Mozilla/5.0 Example Edg/157', 'ip': '61.245.11.124',
                   'country': 'PH', 'region': 'National Capital Region', 'regionCode': '00',
                   'deviceId': 'synthetic-device', 'adsSegmentId': 7203}
        session = example_session() | {'statsigContext': context}
        self.assertEqual(svc.parse_session(json.dumps(session))['session_regions'],
                         {'country': 'PH', 'region': 'National Capital Region', 'area': '00',
                          'ip': '61.245.11.124', 'ua': 'Mozilla/5.0 Example Edg/157'})

    def test_statsig_context_overrides_top_level_metadata(self):
        context = {'ip': '61.245.11.124', 'country': 'PH'}
        session = example_session() | {'ip': '192.0.2.1', 'country': 'CN', 'region': 'Guangdong',
                                       'statsigContext': context}
        self.assertEqual(svc.parse_session(json.dumps(session))['session_regions'],
                         {'country': 'PH', 'region': 'Guangdong', 'ip': '61.245.11.124'})

    def test_malformed_statsig_context_is_ignored(self):
        for context in ('text', 42, [], {'ip': 'bad-ip'}, {'userAgent': 'x' * 201},
                        {'country': {'code': 'PH'}}, {'regionCode': 'A' * 81}):
            with self.subTest(context=context):
                session = example_session() | {'statsigContext': context}
                self.assertEqual(svc.parse_session(json.dumps(session))['session_regions'], {})

    def test_surrounding_text_is_tolerated(self):
        session = json.dumps(example_session())
        for raw in ['QY Translate页面翻译\n' + session, session + '\nQY Translate页面翻译',
                    '复制内容如下：' + session + '以上。']:
            with self.subTest(raw=raw[:20]):
                bundle = svc.parse_session(raw)
                self.assertEqual(bundle['email'], 'friend@example.com')
        with self.assertRaises(Problem):
            svc.parse_session('no json here at all')

    @patch('recharge.guest_views.lookup_ip')
    def test_geoip_requires_current_admin_and_existing_order(self, lookup):
        order, _ = self.create_order()
        path = f'/api/ops/orders/{order.pk}/geoip'
        self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.ops_client(self.regular).get(path).status_code, 403)
        c = self.ops_client()
        self.assertEqual(c.get(f'/api/ops/orders/{uuid.uuid4()}/geoip').status_code, 404)
        lookup.assert_not_called()
        self.assertEqual(c.get(path).json(), {'geo': None})
        lookup.assert_not_called()
        RedemptionOrder.objects.filter(pk=order.pk).update(session_regions={'ip': '61.245.11.124', 'country': 'PH'})
        lookup.return_value = {'country_code': 'PH', 'city': 'Manila'}
        self.assertEqual(c.get(path).json(), {'geo': {'country_code': 'PH', 'city': 'Manila'}})
        lookup.assert_called_once_with('61.245.11.124')
        lookup.side_effect = Problem('账单 IP 归属地查询失败，请稍后重试。', 502)
        self.assertEqual(c.get(path).status_code, 502)

    def test_admin_page_noindex_and_mfa_protected(self):
        self.assertEqual(self.client.get('/admin')['X-Robots-Tag'],'noindex, nofollow, noarchive')
        self.assertEqual(self.client.get('/api/ops/dashboard').status_code,401)
        c=self.ops_client();self.assertEqual(c.get('/api/ops/dashboard').status_code,200)
        s=c.session;s['operator_mfa_at']=time.time()-(settings.OPERATOR_SESSION_SECONDS-1);s.save()
        self.assertEqual(c.get('/api/ops/dashboard').status_code,200)
        self.assertTrue(c.get('/api/session').json()['operator']['mfa_fresh'])
        agent,token=self.pair(c)
        s=c.session;s['operator_mfa_at']=time.time()-(settings.OPERATOR_SESSION_SECONDS+1);s.save()
        self.assertEqual(c.get('/api/ops/dashboard').status_code,401)
        self.assertFalse(c.get('/api/session').json()['operator']['mfa_fresh'])
        # The paired token keeps working after the web session's MFA window expires.
        self.assertEqual(self.post('ops/browser/register',{},c,token=token).status_code,200)
        self.assertEqual(self.post('ops/browser/register',{}).status_code,401)

    @patch('recharge.guest_views.fetch_oregon_address')
    def test_address_requires_current_admin_and_existing_order(self,fetch_address):
        order,_=self.create_order()
        path=f'/api/ops/orders/{order.pk}/address'
        self.assertEqual(self.client.get(path).status_code,401)
        self.assertEqual(self.ops_client(self.regular).get(path).status_code,403)
        c=self.ops_client()
        self.assertEqual(c.get(f'/api/ops/orders/{uuid.uuid4()}/address').status_code,404)
        fetch_address.assert_not_called()
        fetch_address.return_value={'street':'123 Example St','city':'Portland','state':'OR','state_full':'Oregon','postal_code':'97205'}
        response=c.get(path)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json(),{'address':fetch_address.return_value})
        fetch_address.side_effect=Problem('地址暂时获取失败，请稍后重试。',502)
        self.assertEqual(c.get(path).status_code,502)
        order.refresh_from_db()
        self.assertEqual(order.status,'queued')

    def test_non_staff_cannot_login_to_admin(self):
        self.assertEqual(self.post('admin/login',{'username':'ordinary','password':PASSWORD,'totp':'123456'}).status_code,401)
        c=self.ops_client(self.regular)
        self.assertEqual(c.get('/api/ops/dashboard').status_code,403)
        self.assertEqual(self.post('ops/cards/generate',{},c).status_code,403)

    def test_admin_login_totp_is_required_and_not_replayed(self):
        payload={'username':'operator','password':PASSWORD}
        self.assertEqual(self.post('admin/login',payload).status_code,401)
        payload['totp']=totp_code(TOTP_SECRET,int(time.time())//30)
        response=self.post('admin/login',payload)
        self.assertEqual(response.status_code,200)
        self.assertEqual(self.client.session.get_expiry_age(),settings.OPERATOR_SESSION_SECONDS)
        self.assertEqual(response.cookies['sessionid']['max-age'],settings.OPERATOR_SESSION_SECONDS)
        self.assertFalse(self.client.session.get_expire_at_browser_close())
        self.assertEqual(self.post('admin/login',payload,Client()).status_code,401)

    def test_generate_card_once_and_store_only_digest(self):
        product = Product.objects.create(name='ChatGPT Plus 月度充值', platform='GPT', sale_cents=13000)
        operator = self.ops_client()
        payload = {'product_id': str(product.pk), 'sale_cents': 13000, 'request_key': str(uuid.uuid4()),
                   'plan': 'Ignored plan', 'face_cents': 1}
        response = self.post('ops/cards/generate', payload, operator)
        self.assertEqual(response.status_code, 200)
        code = response.json()['code']
        card = RedeemCard.objects.get()
        self.assertEqual(card.plan, product.name)
        self.assertEqual(card.face_cents, product.sale_cents)
        self.assertEqual(card.code_digest, digest(code))
        self.assertNotIn(code, str(list(RedeemCard.objects.values())))
        self.assertEqual(self.post('ops/cards/generate', payload, operator).status_code, 409)
        self.assertEqual(RedeemCard.objects.count(), 1)

    def test_card_generation_amount_and_expiry_validation(self):
        product = Product.objects.create(name='ChatGPT Plus', platform='GPT', sale_cents=9900)
        operator = self.ops_client()
        payload = {'product_id': str(product.pk), 'sale_cents': 9900, 'request_key': str(uuid.uuid4())}
        for value in [True, -1, 0, 9900.0, 500001]:
            self.assertEqual(self.post('ops/cards/generate', payload | {'sale_cents': value}, operator).status_code, 400)
        self.assertEqual(self.post('ops/cards/generate', payload | {'valid_days': 0}, operator).status_code, 400)
        self.assertEqual(self.post('ops/cards/generate', {'plan': 'ChatGPT Plus', 'face_cents': 9900}, operator).status_code, 400)

    def test_card_options_and_generation_use_the_active_catalog(self):
        product = Product.objects.create(name='ChatGPT Plus', platform='GPT', sale_cents=13000)
        draft = Product.objects.create(name='Draft', platform='GPT', sale_cents=9900, active=False)
        gemini = Product.objects.create(name='Gemini', platform='Gemini', sale_cents=9900)
        operator = self.ops_client()
        route = '/api/ops/cards/generate'
        self.assertEqual(self.client.get(route).status_code, 401)
        self.assertEqual(operator.get(route).json()['items'], [
            {'id': str(product.pk), 'name': product.name, 'sale_cents': 13000},
        ])
        for item, displayed_price in [(draft, 9900), (gemini, 9900), (product, 12900)]:
            payload = {'product_id': str(item.pk), 'sale_cents': displayed_price,
                       'request_key': str(uuid.uuid4())}
            self.assertEqual(self.post('ops/cards/generate', payload, operator).status_code, 409)
        self.assertFalse(RedeemCard.objects.exists())

    def test_verify_does_not_consume_card(self):
        card,code=self.card()
        self.assertEqual(self.post('redemption/verify',{'code':code.lower()}).status_code,200)
        card.refresh_from_db();self.assertEqual(card.status,'active')
        self.assertFalse(RedemptionOrder.objects.exists())
        self.assertIn('card',self.client.get('/api/redemption/state').json())

    def test_invalid_revoked_and_expired_codes_fail(self):
        card,code=self.card()
        self.assertEqual(self.post('redemption/verify',{'code':'invalid'}).status_code,400)
        RedeemCard.objects.filter(pk=card.pk).update(expires_at=timezone.now()-timedelta(seconds=1))
        self.assertEqual(self.post('redemption/verify',{'code':code}).status_code,400)
        RedeemCard.objects.filter(pk=card.pk).update(expires_at=timezone.now()+timedelta(days=1),status='revoked')
        self.assertEqual(self.post('redemption/verify',{'code':code}).status_code,400)

    def test_card_rate_limit_cannot_be_bypassed_with_forwarded_ip(self):
        for n in range(30):
            self.client.post('/api/redemption/verify','{}',content_type='application/json',HTTP_X_FORWARDED_FOR=f'10.0.0.{n}')
        self.assertEqual(self.post('redemption/verify',{}).status_code,429)

    def test_no_preview_or_submission_without_verified_card(self):
        p=self.payload()
        self.assertEqual(self.post('redemption/preview',p).status_code,401)
        self.assertEqual(self.post('redemption/submit',p).status_code,401)

    def test_grant_is_browser_bound_and_expires(self):
        _,code=self.card();self.post('redemption/verify',{'code':code})
        self.assertEqual(self.post('redemption/submit',self.payload(),Client()).status_code,401)
        s=self.client.session;s['redemption_grant']['expires']=time.time()-1;s.save()
        self.assertEqual(self.post('redemption/preview',self.payload()).status_code,401)

    def test_preview_redacts_tokens_and_does_not_store_or_consume(self):
        card,code=self.card();self.post('redemption/verify',{'code':code})
        p=self.payload();r=self.post('redemption/preview',p)
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.json()['account']['email'],'friend@example.com')
        self.assertFalse(r.json()['account']['identity_verified'])
        self.assertNotIn('example-session-cookie',r.content.decode())
        self.assertNotIn('accessToken',r.content.decode())
        self.assertFalse(RedemptionOrder.objects.exists())
        card.refresh_from_db();self.assertEqual(card.status,'active')

    def test_parser_rejects_missing_expired_or_malformed_data(self):
        examples=['{}','[]','{incomplete',json.dumps({'user':None}),json.dumps(example_session()|{'expires':'invalid'})]
        examples.append(json.dumps(example_session()|{'expires':(timezone.now()-timedelta(hours=1)).isoformat()}))
        bad=example_session();bad['account']['id']='not-a-uuid';examples.append(json.dumps(bad))
        bad=example_session();bad['user']['email']='invalid';examples.append(json.dumps(bad))
        for raw in examples:
            with self.assertRaises(Problem):svc.parse_session(raw)
        with self.assertRaises(Problem):svc.parse_session('a'*131073)

    def test_submit_encrypts_credentials_and_discards_unused_fields(self):
        order,p=self.create_order()
        card=order.card;card.refresh_from_db();self.assertEqual(card.status,'redeemed')
        self.assertEqual(order.login_mode,'cookie')
        bundle=json.loads(decrypt(order.session_encrypted))
        self.assertIn('sessionToken',bundle)
        self.assertIn('accessToken',bundle)
        self.assertNotIn('features',bundle)
        self.assertNotIn('url',bundle)
        self.assertNotIn('WARNING_BANNER',bundle)
        self.assertNotIn('example-session-cookie',order.session_encrypted)
        self.assertNotIn('example-access-token',order.session_encrypted)
        self.assertNotIn('example-session-cookie',str(list(AuditEvent.objects.values())))
        self.assertLessEqual(order.credential_expires_at,timezone.now()+timedelta(hours=6))
        self.assertNotIn('session_encrypted',self.client.get('/api/redemption/state').content.decode())

    def test_submit_requires_explicit_consent(self):
        card,code=self.card();self.post('redemption/verify',{'code':code})
        self.assertEqual(self.post('redemption/submit',self.payload()|{'consent':False}).status_code,400)
        card.refresh_from_db();self.assertEqual(card.status,'active')

    def test_submit_retries_are_idempotent_and_card_single_use(self):
        order,p=self.create_order()
        self.assertEqual(self.post('redemption/submit',p).json()['order']['id'],str(order.pk))
        self.assertEqual(self.post('redemption/submit',p|{'request_key':str(uuid.uuid4())}).status_code,409)
        self.assertEqual(RedemptionOrder.objects.count(),1)

    def test_public_receipt_is_only_visible_to_its_browser(self):
        order,_=self.create_order()
        response=self.client.get('/api/redemption/state').json()['order']
        self.assertNotEqual(response['email'],'friend@example.com')
        self.assertEqual(Client().get('/api/redemption/state').json(),{})
        self.assertEqual(self.client.get('/api/ops/orders/'+str(order.pk)).status_code,401)

    def test_reset_clears_public_receipt(self):
        self.create_order();self.post('redemption/reset',{})
        self.assertEqual(self.client.get('/api/redemption/state').json(),{})

    def test_full_operator_flow_and_cleanup(self):
        order,_=self.create_order()
        c=self.ops_client()
        start={'action':'start','version':0,'confirmed':True}
        self.assertEqual(self.post(f'ops/orders/{order.pk}/transition',start,c).status_code,200)
        payload={'action':'complete','version':1,'cost_cents':8000,'reference':'real-test-payment','confirmed':True}
        self.assertEqual(self.post(f'ops/orders/{order.pk}/transition',payload,c).status_code,200)
        order.refresh_from_db();self.assertEqual(order.session_encrypted,'')
        self.assertEqual(c.get('/api/ops/dashboard').json()['stats']['profit_cents'],1900)
        self.assertEqual(self.post(f'ops/orders/{order.pk}/transition',payload|{'version':2},c).status_code,409)

    def test_other_operator_cannot_complete_claimed_order(self):
        order,_=self.create_order();svc.change_order(self.operator,order.pk,{'action':'start','version':0,'confirmed':True})
        with self.assertRaises(Problem):svc.change_order(self.other,order.pk,{'action':'complete','version':1,'confirmed':True,'cost_cents':8000,'reference':'test-reference'})

    def test_refund_clears_credentials_immediately(self):
        order,_=self.create_order()
        svc.change_order(self.operator,order.pk,{'action':'refund','version':0,'confirmed':True,'note':'测试，未实际支付'})
        order.refresh_from_db();self.assertEqual(order.session_encrypted,'')
        svc.change_order(self.operator,order.pk,{'action':'confirm_refund','version':1,'confirmed':True,'reference':'refund-test-reference'})
        order.refresh_from_db();self.assertEqual(order.status,'refunded')

    def test_batch_close_retains_orders_and_rejects_stale_paid_and_assigned_orders(self):
        processing, _ = self.create_order()
        stale, _ = self.create_order()
        assigned, _ = self.create_order()
        paid, _ = self.create_order()
        queued, _ = self.create_order()
        c = self.ops_client()
        agent, token = self.pair(c)
        self.assertEqual(self.post(f'ops/orders/{processing.pk}/launch', self.launch_payload(processing), c).status_code, 200)
        job = self.post('ops/browser/claim', {'agent_id': agent}, c, token=token).json()['job']
        svc.change_order(self.operator, stale.pk, {'action': 'start', 'version': 0, 'confirmed': True})
        svc.change_order(self.other, assigned.pk, {'action': 'start', 'version': 0, 'confirmed': True})
        svc.change_order(self.operator, paid.pk, {'action': 'start', 'version': 0, 'confirmed': True})
        paid = svc.change_order(self.operator, paid.pk, {'action': 'complete', 'version': 1, 'confirmed': True,
                                                         'cost_cents': 8000, 'reference': 'synthetic-paid'})
        selected = [{'id': str(order.pk), 'version': version} for order, version in (
            (processing, 1), (stale, 0), (assigned, 1), (paid, paid.version), (queued, 0))]
        payload = {'orders': selected, 'confirmed': True}

        self.assertEqual(self.post('ops/orders/batch-close', payload).status_code, 401)
        self.assertEqual(self.post('ops/orders/batch-close', payload | {'confirmed': False}, c).status_code, 400)
        response = self.post('ops/orders/batch-close', payload, c)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.json()['closed'], response.json()['failed']), (2, 3))
        for order, expected in ((processing, 'closed'), (stale, 'processing'), (assigned, 'processing'),
                                (paid, 'succeeded'), (queued, 'closed')):
            order.refresh_from_db()
            self.assertEqual(order.status, expected)
        self.assertEqual(processing.session_encrypted, '')
        self.assertEqual(queued.session_encrypted, '')
        self.assertEqual(queued.card.status, 'redeemed')
        self.assertEqual(self.client.get('/api/redemption/state').json()['order']['status'], 'closed')
        self.assertEqual(self.post('ops/browser/report', {'agent_id': agent, 'launch_id': job['id'],
                                                          'status': 'opened'}, c, token=token).status_code, 409)
        listing = c.get('/api/ops/dashboard?status=closed').json()
        self.assertEqual({item['id'] for item in listing['orders']['items']},
                         {str(processing.pk), str(queued.pk)})
        self.assertEqual(listing['stats']['profit_cents'], 1900)

    def test_operator_can_correct_completed_cost_and_record_legacy_payment(self):
        order, _ = self.create_order()
        legacy, _ = self.create_order()
        c = self.ops_client()
        svc.change_order(self.operator, order.pk, {'action': 'start', 'version': 0, 'confirmed': True})
        transition = {'action': 'complete', 'version': 1, 'confirmed': True}
        url = f'ops/orders/{order.pk}/transition'
        self.assertEqual(self.post(url, transition, c).status_code, 400)
        self.assertEqual(self.post(url, transition | {'cost_cents': 8000, 'reference': 'synthetic-receipt'}, c).status_code, 200)
        RedemptionOrder.objects.filter(pk=legacy.pk).update(status='succeeded', cost_cents=0, session_encrypted='')
        self.assertEqual(c.get('/api/ops/dashboard').json()['stats']['unrecorded'], 1)

        edit = {'action': 'set_cost', 'version': 2, 'confirmed': True, 'cost_cents': 10500}
        corrected = self.post(url, edit, c).json()['order']
        self.assertEqual(corrected['profit_cents'], -600)
        self.assertEqual(corrected['payment_reference'], 'synthetic-receipt')
        self.assertEqual(self.post(url, edit, c).status_code, 409)
        legacy_url = f'ops/orders/{legacy.pk}/transition'
        missing_receipt = edit | {'version': 0, 'cost_cents': 5000}
        self.assertEqual(self.post(legacy_url, missing_receipt, c).status_code, 400)
        self.assertEqual(self.post(legacy_url, missing_receipt | {'reference': 'synthetic-legacy'}, c).status_code, 200)
        stats = c.get('/api/ops/dashboard').json()['stats']
        self.assertEqual((stats['sales_cents'], stats['cost_cents'], stats['profit_cents'], stats['unrecorded']),
                         (19800, 15500, 4300, 0))

    def test_cleanup_wipes_expired_unfinished_credentials(self):
        order,_=self.create_order()
        RedemptionOrder.objects.filter(pk=order.pk).update(credential_expires_at=timezone.now()-timedelta(seconds=1))
        call_command('cleanup_security',verbosity=0)
        order.refresh_from_db();self.assertEqual(order.session_encrypted,'')

    def test_access_token_only_order_can_launch_and_claim(self):
        order,_=self.create_order(False);c=self.ops_client();agent,token=self.pair(c)
        r=self.post(f'ops/orders/{order.pk}/launch',self.launch_payload(order),c)
        self.assertEqual(r.status_code,200,r.content)
        job=self.post('ops/browser/claim',{'agent_id':agent},c,token=token).json()['job']
        self.assertEqual(job['sessionToken'],'')
        self.assertTrue(job['accessToken'].startswith('example-access-token'))

    def test_launch_requires_connected_helper_and_fresh_credentials(self):
        order,_=self.create_order();c=self.ops_client()
        self.assertEqual(self.post(f'ops/orders/{order.pk}/launch',self.launch_payload(order),c).status_code,409)
        agent,token=self.pair(c)
        RedemptionOrder.objects.filter(pk=order.pk).update(credential_expires_at=timezone.now()-timedelta(seconds=1))
        self.assertEqual(self.post(f'ops/orders/{order.pk}/launch',self.launch_payload(order),c).status_code,409)

    def test_helper_pair_claim_once_report_and_tokens_stay_private(self):
        order,_=self.create_order();c=self.ops_client();agent,token=self.pair(c)
        r=self.post(f'ops/orders/{order.pk}/launch',self.launch_payload(order),c);self.assertEqual(r.status_code,200)
        job=self.post('ops/browser/claim',{'agent_id':agent},c,token=token).json()['job']
        self.assertTrue(job['sessionToken'].startswith('example-session-cookie'))
        self.assertTrue(job['accessToken'].startswith('example-access-token'))
        self.assertIsNone(self.post('ops/browser/claim',{'agent_id':agent},c,token=token).json()['job'])
        self.assertEqual(self.post('ops/browser/report',{'agent_id':agent,'launch_id':job['id'],'status':'opened'},c,token=token).status_code,200)
        order.refresh_from_db();self.assertIsNotNone(order.browser_verified_at)
        self.assertEqual(self.client.get(f'/api/ops/orders/{order.pk}/session').status_code,404)
        public_state=self.client.get('/api/redemption/state').content.decode()
        self.assertNotIn('example-access-token',public_state)
        self.assertNotIn('example-session-cookie',public_state)

    def test_pairing_cannot_be_used_from_different_session_or_operator(self):
        c=self.ops_client();agent,token=self.pair(c)
        self.assertEqual(self.post('ops/browser/claim',{'agent_id':agent},c,token='not-the-paired-token').status_code,401)
        self.assertEqual(self.post('ops/browser/claim',{'agent_id':agent},self.ops_client()).status_code,401)
        self.assertEqual(self.post('ops/browser/claim',{'agent_id':agent}).status_code,401)
        other_agent,other_token=self.pair(self.ops_client(self.other))
        self.assertEqual(self.post('ops/browser/claim',{'agent_id':agent},self.ops_client(self.other),token=other_token).status_code,403)
        self.assertEqual(self.post('ops/browser/claim',{'agent_id':other_agent},c,token=token).status_code,403)

    def test_pairing_flow_delivers_token_once_and_lists_pending_only(self):
        pairing=self.post('ops/browser/pair/start').json()
        self.assertRegex(pairing['code'],r'^[23456789]{6}$')
        self.assertEqual(self.post('ops/browser/pair/wait',{'pair_id':pairing['pair_id']}).json(),{'status':'pending'})
        self.assertEqual(self.post('ops/browser/pair/approve',{'pair_id':pairing['pair_id']}).status_code,401)
        c=self.ops_client()
        listing=self.post('ops/browser/pair/list',{},c).json()['pairings']
        self.assertEqual([item['code'] for item in listing],[pairing['code']])
        self.assertEqual(self.post('ops/browser/pair/approve',{'pair_id':pairing['pair_id']},c).status_code,200)
        delivered=self.post('ops/browser/pair/wait',{'pair_id':pairing['pair_id']}).json()
        self.assertEqual(delivered['status'],'approved')
        agent=BrowserAgent.objects.get(pk=delivered['agent_id'])
        self.assertEqual(agent.operator,self.operator)
        # The token is delivered exactly once; replaying the wait yields nothing.
        self.assertEqual(self.post('ops/browser/pair/wait',{'pair_id':pairing['pair_id']}).status_code,410)
        self.assertEqual(self.post('ops/browser/pair/list',{},c).json()['pairings'],[])
        self.assertEqual(self.post('ops/browser/register',{},token=delivered['token']).json()['agent_id'],delivered['agent_id'])

    def test_agent_token_can_poll_order_status(self):
        order,_=self.create_order();c=self.ops_client();agent,token=self.pair(c)
        self.post(f'ops/orders/{order.pk}/launch',self.launch_payload(order),c)
        response=self.get(f'ops/orders/{order.pk}',token=token)
        self.assertEqual(response.status_code,200,response.content)
        self.assertTrue(response.json()['order']['credential_available'])
        # 网页 session 与匿名路径行为不变。
        self.assertEqual(self.get(f'ops/orders/{order.pk}',c).status_code,200)
        self.assertEqual(self.get(f'ops/orders/{order.pk}').status_code,401)

    def test_pair_wait_rejects_unknown_and_expired_pairings(self):
        self.assertEqual(self.post('ops/browser/pair/wait',{'pair_id':str(uuid.uuid4())}).status_code,404)
        pairing=self.post('ops/browser/pair/start').json()
        BrowserPairing.objects.filter(pk=pairing['pair_id']).update(expires_at=timezone.now()-timedelta(seconds=1))
        self.assertEqual(self.post('ops/browser/pair/wait',{'pair_id':pairing['pair_id']}).status_code,410)

    def test_agent_endpoints_reject_missing_or_invalid_token(self):
        self.assertEqual(self.post('ops/browser/register',{}).status_code,401)
        self.assertEqual(self.post('ops/browser/register',{},token='not-a-token').status_code,401)
        pairing=self.post('ops/browser/pair/start').json()
        self.post('ops/browser/pair/approve',{'pair_id':pairing['pair_id']},self.ops_client())
        delivered=self.post('ops/browser/pair/wait',{'pair_id':pairing['pair_id']}).json()
        self.assertEqual(self.post('ops/browser/claim',{'agent_id':delivered['agent_id']},token=delivered['token']+'x').status_code,401)
        self.assertEqual(self.post('ops/browser/claim',{'agent_id':str(uuid.uuid4())},token=delivered['token']).status_code,403)

    def test_launch_does_not_duplicate_and_cannot_claim_after_refund(self):
        order,_=self.create_order();c=self.ops_client();agent,token=self.pair(c)
        self.post(f'ops/orders/{order.pk}/launch',self.launch_payload(order),c)
        order.refresh_from_db()
        self.assertEqual(self.post(f'ops/orders/{order.pk}/launch',self.launch_payload(order),c).status_code,409)
        svc.change_order(self.operator,order.pk,{'action':'refund','version':order.version,'confirmed':True,'note':'测试停止，尚未支付'})
        self.assertIsNone(self.post('ops/browser/claim',{'agent_id':agent},c,token=token).json()['job'])

    def test_database_rejects_paid_order_without_receipt(self):
        order,_=self.create_order()
        with self.assertRaises(IntegrityError),transaction.atomic():
            RedemptionOrder.objects.filter(pk=order.pk).update(status='succeeded')

    @override_settings(DAILY_REDEEM_LIMIT_CENTS=1)
    def test_daily_cap_does_not_consume_card(self):
        card,code=self.card();self.post('redemption/verify',{'code':code})
        self.assertEqual(self.post('redemption/submit',self.payload()).status_code,409)
        card.refresh_from_db();self.assertEqual(card.status,'active')

    def test_csrf_enforced_and_cross_origin_denied(self):
        c=Client(enforce_csrf_checks=True);_,code=self.card()
        self.assertEqual(self.post('redemption/verify',{'code':code},c).status_code,403)
        token=c.get('/api/session').json()['csrf']
        r=c.post('/api/redemption/verify',json.dumps({'code':code}),content_type='application/json',HTTP_X_CSRFTOKEN=token,HTTP_ORIGIN='https://attacker.invalid')
        self.assertEqual(r.status_code,403)
        r=c.post('/api/redemption/verify',json.dumps({'code':code}),content_type='application/json',HTTP_X_CSRFTOKEN=token)
        self.assertEqual(r.status_code,200)

    def test_response_headers_and_body_limit(self):
        r=self.client.get('/api/session');self.assertIn('no-store',r['Cache-Control']);self.assertTrue(r.cookies['csrftoken']['httponly'])
        self.assertIn("frame-ancestors 'none'",r['Content-Security-Policy'])
        self.assertEqual(self.client.post('/api/redemption/verify','x'*270000,content_type='application/json').status_code,413)
        self.assertEqual(self.client.get('/api/redemption/verify').status_code,405)
        self.assertEqual(self.client.post('/api/redemption/verify',{}).status_code,415)


class CompanionTests(TestCase):
    def test_remote_http_and_credential_urls_are_rejected(self):
        for server in ['http://example.com','https://user:pass@example.com','https://example.com/path','https://example.com?token=x']:
            with self.assertRaises(ValueError):Api(server)
        self.assertEqual(Api('http://localhost:8000').server,'http://localhost:8000')

    def test_identity_requires_both_email_and_account(self):
        expected={'email':'friend@example.com','account_id':'abc'}
        self.assertTrue(verified_identity({'email':'FRIEND@example.com','account_id':'abc'},expected))
        self.assertFalse(verified_identity({'email':'friend@example.com','account_id':'other'},expected))
        self.assertFalse(verified_identity(None,expected))

    @staticmethod
    def synthetic_job(**extra):
        claims={'https://api.openai.com/auth':{'chatgpt_account_id':'abc'},
                'https://api.openai.com/profile':{'email':'friend@example.com'},
                'exp':int(time.time())+3600}
        token='h.'+base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=')+'.s'
        return {'email':'friend@example.com','account_id':'abc','sessionToken':'synthetic-cookie',
                'accessToken':token,'expires':(timezone.now()+timedelta(hours=1)).isoformat(),**extra}

    @staticmethod
    def checkout_result(data, status=200):
        return {'http_status':status,'data':data,'text':json.dumps(data)[:200] if status==200 else 'error'}

    def mock_browser(self):
        browser=MagicMock();context=browser.new_context.return_value;page=context.new_page.return_value
        page.goto.return_value.status=200
        page.get_by_text.return_value.filter.return_value.count.return_value=0
        return browser,context,page

    @staticmethod
    def hide_upgrade_button(page):
        """Make the official pricing modal unreachable so open_order falls back to the API."""
        page.locator.return_value.first.is_visible.return_value=False
        page.get_by_role.return_value.first.wait_for.side_effect=RuntimeError('no upgrade button')

    def test_cookie_order_checks_out_through_official_ui(self):
        browser,context,page=self.mock_browser()
        page.url='https://chatgpt.com/checkout/openai_llc/oaics_ui'
        identity={'email':'friend@example.com','account_id':'abc'}
        page.evaluate.side_effect=[identity, identity]
        result,_=open_order(browser,self.synthetic_job())
        self.assertIs(result,context)
        self.assertEqual(context.add_cookies.call_args.args[0][0]['domain'],'.chatgpt.com')
        self.assertEqual([call.args[0] for call in page.goto.call_args_list],
                         ['https://chatgpt.com/robots.txt', 'https://chatgpt.com/#pricing'])
        # The official front-end created the session itself: only the two identity checks ran in-page.
        self.assertEqual(page.evaluate.call_count,2)

    def test_cookie_fallback_creates_custom_checkout_with_official_shape(self):
        browser,context,page=self.mock_browser()
        self.hide_upgrade_button(page)
        page.url='https://chatgpt.com/checkout/openai_llc/oaics_x'
        checkout=self.checkout_result({'tag':'custom_checkout_session','checkout_session_id':'oaics_x',
                                       'processor_entity':'openai_llc'})
        page.evaluate.side_effect=[{'email':'friend@example.com','account_id':'abc'}, checkout,
                                   {'email':'friend@example.com','account_id':'abc'}]
        with patch.dict(os.environ,{'CHATGPT_BILLING_COUNTRY':'US','CHATGPT_BILLING_CURRENCY':'USD'}):
            result,_=open_order(browser,self.synthetic_job())
        self.assertIs(result,context)
        self.assertEqual(page.goto.call_args_list[-1].args[0],
                         'https://chatgpt.com/checkout/openai_llc/oaics_x')
        args=page.evaluate.call_args_list[1].args[1]
        self.assertEqual(args['body']['checkout_ui_mode'],'custom')
        self.assertEqual(args['body']['checkout_source'],'chatgpt_web_merged')
        self.assertIn('purchase_attempt_id',args['body'])
        self.assertNotIn('Authorization',args['headers'])
        self.assertEqual(args['headers']['chatgpt-account-id'],'abc')
        self.assertEqual(page.evaluate.call_count,3)

    def test_checkout_uses_complete_hosted_url_without_stripe_init(self):
        browser,context,page=self.mock_browser()
        page.url='https://pay.openai.com/c/pay/cs_live_9'
        checkout=self.checkout_result({'url':'https://pay.openai.com/c/pay/cs_live_9#fid=ok'})
        page.evaluate.side_effect=[{'accounts':['abc']}, checkout]
        with patch.dict(os.environ,{'CHATGPT_BILLING_COUNTRY':'US','CHATGPT_BILLING_CURRENCY':'USD'}):
            result,_=open_order(browser,self.synthetic_job(sessionToken=''))
        self.assertIs(result,context)
        context.add_cookies.assert_not_called()
        self.assertEqual(page.goto.call_args_list[-1].args[0],'https://pay.openai.com/c/pay/cs_live_9#fid=ok')
        context.request.post.assert_not_called()

    def test_checkout_failure_keeps_entry_window_and_reports_manual_path(self):
        browser,context,page=self.mock_browser()
        self.hide_upgrade_button(page)
        page.url='https://chatgpt.com/#pricing'
        identity={'email':'friend@example.com','account_id':'abc'}
        page.evaluate.side_effect=[identity, self.checkout_result(None,status=400)]
        with patch.dict(os.environ,{'CHATGPT_BILLING_COUNTRY':'US','CHATGPT_BILLING_CURRENCY':'USD'}):
            with self.assertRaisesRegex(ValueError,'接口建单未成功') as caught:
                open_order(browser,self.synthetic_job())
        self.assertIs(caught.exception.context,context)
        context.close.assert_not_called()
        # 失败不再跳转账单页：窗口停在官方升级入口，管理员手动点击升级。
        self.assertEqual([call.args[0] for call in page.goto.call_args_list],
                         ['https://chatgpt.com/robots.txt', 'https://chatgpt.com/#pricing'])

    def test_access_token_for_another_account_is_rejected_before_any_navigation(self):
        job=self.synthetic_job()
        job['accessToken']='h.'+base64.urlsafe_b64encode(json.dumps(
            {'https://api.openai.com/auth':{'chatgpt_account_id':'other-account'},
             'exp':int(time.time())+3600}).encode()).decode().rstrip('=')+'.s'
        page=MagicMock()
        with self.assertRaises(ValueError):verify_access_token(page,job)
        page.evaluate.assert_not_called()

    def test_access_token_missing_from_official_account_list_is_rejected(self):
        job=self.synthetic_job(sessionToken='')
        page=MagicMock()
        page.evaluate.return_value={'accounts':['another-account']}
        with self.assertRaisesRegex(ValueError,'官方账户列表'):
            verify_access_token(page,job)

    def test_web_identity_mismatch_keeps_window_for_manual_review(self):
        browser,context,page=self.mock_browser()
        page.url='https://chatgpt.com/robots.txt'
        page.evaluate.return_value={'email':'wrong@example.com','account_id':'abc'}
        with self.assertRaises(ValueError) as caught:open_order(browser,self.synthetic_job())
        self.assertIs(caught.exception.context,context)
        context.close.assert_not_called()

    def test_diagnose_mode_reports_checkout_fields_and_payment_page_state(self):
        browser,context,page=self.mock_browser()
        page.url='https://pay.openai.com/c/pay/cs_live_5#fid=abc'
        checkout=self.checkout_result({'url':'https://pay.openai.com/c/pay/cs_live_5#fid=abc',
                                       'checkout_session_id':'cs_live_5','publishable_key':'pk_live_x',
                                       'client_secret':'cs_live_5_secret_abc'})
        page.evaluate.side_effect=[{'accounts':['abc']}, checkout,
                                   {'stripe_global':False,'stripe_frames':0,'card_fields':2}]
        with patch('builtins.print') as logs, \
                patch.dict(os.environ,{'CHATGPT_BILLING_COUNTRY':'US','CHATGPT_BILLING_CURRENCY':'USD'}):
            open_order(browser,self.synthetic_job(sessionToken=''),diagnose_session=True)
        text='\n'.join(entry.args[0] for entry in logs.call_args_list)
        self.assertIn('checkout_session_id',text)
        self.assertIn('cs_live_5#fid=abc',text)
        self.assertIn('卡号输入字段：2 个',text)


class GeoIpSourceTests(SimpleTestCase):
    def payload(self):
        return {'ip': '61.245.11.124', 'success': True, 'country_code': 'PH', 'country': 'Philippines',
                'region': 'National Capital Region', 'city': 'Manila',
                'connection': {'asn': 19970, 'isp': 'R&R Managed Telecom Services', 'org': 'Discard this'},
                'latitude': 14.6, 'longitude': 120.98, 'flag': {'emoji': '🇵🇭'}, 'capital': 'Discard this'}

    @patch('recharge.geoip.urllib.request.build_opener')
    def test_only_geo_fields_are_returned_and_request_is_get(self, build_opener):
        response = build_opener.return_value.open.return_value.__enter__.return_value
        response.read.return_value = json.dumps(self.payload()).encode()
        geo = lookup_ip('61.245.11.124')
        self.assertEqual(geo, {'country_code': 'PH', 'country': 'Philippines',
                               'region': 'National Capital Region', 'city': 'Manila',
                               'isp': 'R&R Managed Telecom Services'})
        args, kwargs = build_opener.return_value.open.call_args
        self.assertEqual(args[0].full_url, 'https://ipwho.is/61.245.11.124')
        self.assertIsNone(args[0].data)
        self.assertEqual(kwargs['timeout'], 8)

    @patch('recharge.geoip.urllib.request.build_opener')
    def test_invalid_or_unavailable_source_returns_retryable_error(self, build_opener):
        response = build_opener.return_value.open.return_value.__enter__.return_value
        failed = self.payload(); failed['success'] = False
        empty = self.payload(); empty['country_code'] = ''; empty['country'] = ''; empty['city'] = ''
        for raw in [b'not json', b'[]', b'x' * 65537, json.dumps(failed).encode(), json.dumps(empty).encode()]:
            with self.subTest(raw=raw[:40]):
                response.read.return_value = raw
                with self.assertRaises(Problem) as caught: lookup_ip('61.245.11.124')
                self.assertEqual(caught.exception.status, 502)
        with self.assertRaises(Problem) as caught: lookup_ip('not-an-ip')
        self.assertEqual(caught.exception.status, 502)
        build_opener.return_value.open.side_effect = TimeoutError('source unavailable')
        with self.assertRaises(Problem) as caught: lookup_ip('61.245.11.124')
        self.assertEqual(caught.exception.status, 502)


class AddressSourceTests(SimpleTestCase):
    def source(self):
        return {'status':'ok','address':{'Address':'123  Example St','City':'Portland',
            'State':'OR','State_Full':'Oregon','Zip_Code':'97205',
            'Full_Name':'Discard this','Telephone':'Discard this','Credit_Card_Number':'Discard this','CVV2':'Discard this'}}

    @patch('recharge.address_source.urllib.request.build_opener')
    def test_only_address_fields_are_returned_and_request_is_fixed(self,build_opener):
        response=build_opener.return_value.open.return_value.__enter__.return_value
        response.read.return_value=json.dumps(self.source()).encode()
        address=fetch_oregon_address()
        self.assertEqual(address,{'street':'123 Example St','city':'Portland','state':'OR',
                                 'state_full':'Oregon','postal_code':'97205'})
        args,kwargs=build_opener.return_value.open.call_args
        self.assertEqual(args[0].full_url,API_URL)
        self.assertEqual(json.loads(args[0].data),{'path':'/usa-address/oregon','method':'address'})
        self.assertNotIn('Cookie',args[0].headers)
        self.assertEqual(kwargs['timeout'],8)

    @patch('recharge.address_source.urllib.request.build_opener')
    def test_invalid_or_unavailable_source_returns_retryable_error(self,build_opener):
        response=build_opener.return_value.open.return_value.__enter__.return_value
        invalid_state=self.source();invalid_state['address']['State']='CA'
        missing_street=self.source();del missing_street['address']['Address']
        for raw in [b'not json',b'[]',b'{"status":"error"}',json.dumps(invalid_state).encode(),
                    json.dumps(missing_street).encode(),b'x'*65537]:
            with self.subTest(raw=raw[:60]):
                response.read.return_value=raw
                with self.assertRaises(Problem) as caught:fetch_oregon_address()
                self.assertEqual(caught.exception.status,502)
        build_opener.return_value.open.side_effect=TimeoutError('source unavailable')
        with self.assertRaises(Problem) as caught:fetch_oregon_address()
        self.assertEqual(caught.exception.status,502)


class GuestConcurrencyTests(TransactionTestCase):
    def test_parallel_redemption_creates_one_order(self):
        operator=get_user_model().objects.create_user('concurrent',is_staff=True)
        card,_=svc.generate_card(operator,{'plan':'GPT Plus','face_cents':9900,'request_key':str(uuid.uuid4())})
        raw=json.dumps(example_session());barrier=Barrier(2)
        def attempt(_):
            connections.close_all()
            try:
                barrier.wait(timeout=10)
                svc.submit_session(card.pk,{'session_json':raw,'request_key':str(uuid.uuid4()),'consent':True})
                return True
            except (Problem,OperationalError):return False
            finally:connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(attempt,range(2)))
        self.assertEqual(sum(results),1);self.assertEqual(RedemptionOrder.objects.count(),1)
