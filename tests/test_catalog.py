import json
import time
import uuid

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from recharge.models import AuditEvent, Product, Purchase


class CatalogTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.operator = get_user_model().objects.create_user('catalog-operator', is_staff=True)
        cls.product = Product.objects.create(name='GPT Plus 测试月卡', platform='GPT',
                                             description='测试商品说明', sale_cents=9900)
        cls.draft = Product.objects.create(name='GPT 未发布草稿', platform='GPT',
                                           description='草稿', active=False, sale_cents=None)
        cls.claude = Product.objects.create(name='Claude 测试商品', platform='Claude',
                                            description='其他类型', sale_cents=19900)

    def operator_client(self, csrf=False):
        client = Client(enforce_csrf_checks=csrf)
        client.force_login(self.operator)
        session = client.session
        session['operator_mfa_at'] = time.time()
        session.save()
        return client

    def payload(self, **changes):
        return {'id': str(self.product.pk), 'name': self.product.name, 'platform': 'GPT',
                'description': self.product.description, 'sale_cents': 12950, 'active': True,
                'target_label': self.product.target_label, 'target_help': self.product.target_help,
                **changes}

    def save_product(self, client, **changes):
        return client.post('/api/ops/products', json.dumps(self.payload(**changes)),
                           content_type='application/json')

    def test_public_catalog_and_details_show_configured_products(self):
        response = self.client.get('/products')
        self.assertContains(response, self.product.name)
        self.assertContains(response, '99.00')
        self.assertNotContains(response, self.draft.name)
        self.assertNotContains(response, self.claude.name)
        detail = self.client.get(f'/products/{self.product.pk}')
        self.assertContains(detail, self.product.description)
        self.assertContains(detail, 'data-contact-open')
        self.assertNotContains(detail, '/pay?product=')
        for hidden in (self.draft, self.claude):
            self.assertEqual(self.client.get(f'/products/{hidden.pk}').status_code, 404)

    def test_home_and_configurable_product_details(self):
        self.assertTemplateUsed(self.client.get('/'), 'catalog.html')
        self.assertTemplateUsed(self.client.get('/redeem'), 'index.html')
        response = self.save_product(self.operator_client(), details='第一段\n<script>sample</script>')
        self.assertEqual(response.status_code, 200)
        detail = self.client.get(f'/products/{self.product.pk}')
        self.assertContains(detail, '第一段<br>&lt;script&gt;sample&lt;/script&gt;')
        self.assertContains(detail, 'id="product-contacts"')
        self.assertNotContains(detail, 'href="/redeem"')
        self.product.name = 'Gemini Pro 会员代充'
        self.product.save()
        self.assertContains(self.client.get(f'/products/{self.product.pk}'),
                            'href="https://mbd.pub/o/bread/YZaXlJhqag=="')

    def test_product_detail_validation_and_legacy_updates(self):
        admin = self.operator_client()
        self.assertEqual(self.save_product(admin, details='详情正文').status_code, 200)
        self.assertEqual(self.save_product(admin).json()['product']['details'], '详情正文')
        self.assertEqual(self.save_product(admin, details='x' * 4001).status_code, 400)

    def test_empty_catalog_and_product_text_are_safe(self):
        Product.objects.filter(platform='GPT').update(active=False)
        self.assertContains(self.client.get('/products'), 'class="store-empty"', count=4)
        self.assertNotContains(self.client.get('/products'), 'class="product-card"')
        self.product.name = '<script>alert(1)</script>'
        self.product.active = True
        self.product.save()
        response = self.client.get('/products')
        self.assertContains(response, '&lt;script&gt;alert(1)&lt;/script&gt;')
        self.assertNotContains(response, '<script>alert(1)</script>')

    def test_management_requires_staff_fresh_mfa_and_csrf(self):
        self.assertEqual(self.client.get('/api/ops/products').status_code, 401)
        ordinary = get_user_model().objects.create_user('catalog-buyer')
        self.client.force_login(ordinary)
        self.assertEqual(self.client.get('/api/ops/products').status_code, 403)
        admin = self.operator_client(csrf=True)
        self.assertEqual(self.save_product(admin).status_code, 403)
        session = admin.session
        session['operator_mfa_at'] = 0
        session.save()
        self.assertEqual(admin.get('/api/ops/products').status_code, 401)
        shell = self.client.get('/admin/products')
        self.assertEqual(shell['X-Robots-Tag'], 'noindex, nofollow, noarchive')
        self.assertNotContains(shell, self.product.name)

    def test_admin_can_price_publish_and_unpublish_a_draft(self):
        admin = self.operator_client()
        items = admin.get('/api/ops/products').json()['items']
        self.assertIn(str(self.draft.pk), [item['id'] for item in items])
        self.assertNotIn(str(self.claude.pk), [item['id'] for item in items])
        response = self.save_product(admin, id=str(self.draft.pk), name='GPT 新方案', sale_cents=15925)
        self.assertEqual(response.status_code, 200)
        self.assertContains(self.client.get(f'/products/{self.draft.pk}'), '159.25')
        self.assertTrue(AuditEvent.objects.filter(action='product.saved', object_id=str(self.draft.pk)).exists())
        self.assertEqual(self.save_product(admin, id=str(self.draft.pk), active=False, sale_cents=None).status_code, 200)
        self.assertEqual(self.client.get(f'/products/{self.draft.pk}').status_code, 404)
        self.assertEqual(self.save_product(admin, id=None, name='GPT 新增商品').status_code, 200)
        for price in (0, -1, 10.5, True, None):
            self.assertEqual(self.save_product(admin, sale_cents=price).status_code, 400)

    def test_admin_can_delete_products_without_orders_only(self):
        admin = self.operator_client()
        created = self.save_product(admin, id=None, name='可删除商品', sale_cents=1000).json()['product']
        response = admin.post('/api/ops/products',
                              json.dumps({'action': 'delete', 'id': created['id']}),
                              content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['deleted'])
        self.assertFalse(Product.objects.filter(pk=created['id']).exists())
        self.assertTrue(AuditEvent.objects.filter(
            action='product.deleted', object_id=created['id']).exists())

        buyer = get_user_model().objects.create_user('catalog-delete-buyer')
        Purchase.objects.create(buyer=buyer, product=self.product, product_name=self.product.name,
                                platform='GPT', sale_cents=9900, request_key=uuid.uuid4())
        blocked = admin.post('/api/ops/products',
                             json.dumps({'action': 'delete', 'id': str(self.product.pk)}),
                             content_type='application/json')
        self.assertEqual(blocked.status_code, 409)
        self.assertTrue(Product.objects.filter(pk=self.product.pk).exists())

        missing = admin.post('/api/ops/products',
                             json.dumps({'action': 'delete', 'id': str(uuid.uuid4())}),
                             content_type='application/json')
        self.assertEqual(missing.status_code, 404)

        hidden = Product.objects.create(name='不在目录商品', platform='Other',
                                        description='目录外', sale_cents=1000)
        outside = admin.post('/api/ops/products',
                             json.dumps({'action': 'delete', 'id': str(hidden.pk)}),
                             content_type='application/json')
        self.assertEqual(outside.status_code, 404)
        self.assertTrue(Product.objects.filter(pk=hidden.pk).exists())

    def test_empty_categories_show_no_products_and_legacy_links_redirect(self):
        home = self.client.get('/')
        self.assertContains(home, 'class="product-card"', count=1)
        self.assertContains(home, 'class="store-empty"', count=3)
        for platform, slug in (('Gemini', 'gemini'), ('Claude Code', 'claude-code')):
            catalog = self.client.get('/products', {'type': platform})
            self.assertContains(catalog, 'class="store-empty"', count=1)
            self.assertNotContains(catalog, 'class="product-card"')
            query = platform.replace(' ', '+')
            self.assertRedirects(self.client.get(f'/products/services/{slug}'), f'/products?type={query}')
        self.assertEqual(self.client.get('/products/services/unknown').status_code, 404)
        self.assertEqual(self.client.get('/products', {'type': 'unknown'}).status_code, 404)

    def test_esim_card_and_reader_share_the_network_category(self):
        Product.objects.create(name='eSIM 测试空白卡', platform='eSIM 空白卡', sale_cents=1999)
        Product.objects.create(name='eSIM 测试读卡器', platform='eSIM 读卡器', sale_cents=2999)
        network = self.client.get('/products', {'type': 'network'})
        self.assertContains(network, '网络设备')
        self.assertContains(network, 'eSIM 测试空白卡')
        self.assertContains(network, 'eSIM 测试读卡器')
        self.assertNotContains(network, self.product.name)
        legacy = self.client.get('/products', {'type': 'eSIM 空白卡'})
        self.assertContains(legacy, 'eSIM 测试空白卡')
        self.assertContains(legacy, 'eSIM 测试读卡器')
        self.assertRedirects(self.client.get('/products/services/network'), '/products?type=network')
        self.assertRedirects(self.client.get('/products/services/esim-card'), '/products?type=network')

    def test_platform_covers_and_claude_code_catalog(self):
        home = self.client.get('/')
        self.assertContains(home, '/static/products/chatgpt.webp')
        self.assertNotContains(home, '/static/products/claude.webp')
        admin = self.operator_client()
        response = self.save_product(admin, id=None, platform='Claude Code', name='Claude Code 测试方案')
        self.assertEqual(response.status_code, 200)
        product_id = response.json()['product']['id']
        listing = self.client.get('/products', {'type': 'Claude Code'})
        self.assertContains(listing, 'Claude Code 测试方案')
        self.assertNotContains(listing, self.claude.name)
        self.assertContains(self.client.get(f'/products/{product_id}'), '/static/products/claude.webp')

    def test_admin_can_publish_and_price_a_gemini_plan(self):
        admin = self.operator_client()
        response = self.save_product(admin, id=None, platform='Gemini', name='Gemini 测试方案', sale_cents=18888)
        self.assertEqual(response.status_code, 200)
        product_id = response.json()['product']['id']
        public = self.client.get('/products', {'type': 'Gemini'})
        self.assertContains(public, 'Gemini 测试方案')
        self.assertContains(public, '188.88')
        self.assertContains(public, '/static/products/gemini.png')
        self.assertNotContains(self.client.get('/products', {'type': 'GPT'}), 'Gemini 测试方案')
        self.assertIn(product_id, [item['id'] for item in admin.get('/api/ops/products').json()['items']])
        detail = self.client.get(f'/products/{product_id}')
        self.assertContains(detail, 'Gemini 测试方案')
        self.assertContains(detail, 'data-contact-open')
