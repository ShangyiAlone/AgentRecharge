import json

from django.contrib.auth import get_user_model
from django.test import TestCase

from recharge.models import Product


class CustomerContactsTests(TestCase):
    def test_context_processor_exposes_configured_contacts(self):
        contacts = [{'id': 'telegram', 'label': 'Telegram', 'value': '@demo', 'url': 'https://t.me/demo'}]
        with self.settings(CUSTOMER_CONTACTS=contacts):
            response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="customer-contacts"')
        self.assertContains(response, 'https://t.me/demo')
        self.assertNotContains(response, 'https://t.me/ExampleSupport')

    def test_store_and_admin_pages_embed_contacts(self):
        Product.objects.create(name='GPT 测试商品', platform='GPT', description='测试', sale_cents=9900)
        contacts = [{'id': 'whatsapp', 'label': 'WhatsApp', 'value': '+1 555 010 0000',
                     'url': 'https://wa.me/15550100000'}]
        operator = get_user_model().objects.create_user('contacts-operator', is_staff=True)
        self.client.force_login(operator)
        session = self.client.session
        session['operator_mfa_at'] = __import__('time').time()
        session.save()
        with self.settings(CUSTOMER_CONTACTS=contacts):
            for path in ('/', '/redeem', '/admin'):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200, path)
                self.assertContains(response, json.dumps(contacts, ensure_ascii=False)[1:-1], html=False)
