"""Optional UI regression: .venv/bin/python tests/browser_i18n.py (synthetic data only)."""
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import django
from django.template.loader import render_to_string
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django.setup()
BASE = 'http://localhost:8766'
LANGUAGES = ('zh-CN', 'ru', 'be', 'fa', 'en')
LOCALES = ('zh-CN', 'ru-RU', 'be-BY', 'fa-IR', 'en-US')
COMMAND = '.venv/bin/python scripts/fulfillment_browser.py --server https://recharge.example.com --browser-mode payment'
RAW_PLAN = 'Plan <script>synthetic</script>'
RAW_NOTE = '核对账户 <script>synthetic</script>'
SESSION = json.dumps({'user': {'email': 'friend@example.test'}, 'account': {'id': 'synthetic-account'}, 'accessToken': 'synthetic-token', 'expires': '2099-01-01T00:00:00Z'})


def fixture_page(browser, language, locale, admin=False):
    context = browser.new_context(locale=locale, permissions=['clipboard-read', 'clipboard-write'], viewport={'width': 1280, 'height': 1000})
    page = context.new_page()
    data = {'logged_in': False, 'receipt': False, 'bad_code': False, 'bad_login': False, 'errors': [], 'requests': []}
    card = {'id': 'synthetic-card', 'plan': RAW_PLAN, 'face_cents': 9900, 'hint': 'ABC123', 'status': 'active', 'expires_at': '2099-01-01T00:00:00Z'}
    order = {'id': '11111111-1111-4111-8111-111111111111', 'plan': RAW_PLAN, 'status': 'processing' if admin else 'queued', 'email': 'friend@example.test', 'face_cents': 9900, 'plan_type': 'free', 'assigned_to': 'operator', 'created_at': '2026-11-18T02:00:00+08:00', 'credential_expires_at': '2099-01-01T00:00:00Z', 'credential_available': True, 'login_mode': 'cookie', 'identity_verified': False, 'browser_status': '', 'version': 1, 'note': ''}
    data['orders'] = [order]
    account = {'email': 'friend@example.test', 'account_id': 'synthetic-account', 'plan_type': 'free', 'login_mode': 'cookie'}

    def route_request(route):
        url = urlsplit(route.request.url)
        path = url.path
        templates = {'/redeem': 'index.html', '/admin': 'admin.html', '/admin/products': 'products_admin.html'}
        if path in templates:
            return route.fulfill(body=render_to_string(templates[path]), content_type='text/html')
        if path.startswith('/static/'):
            return route.fulfill(path=str(ROOT / path.lstrip('/')),
                                 content_type='text/javascript' if path.endswith('.js') else 'text/css' if path.endswith('.css') else 'image/svg+xml')
        payload = json.loads(route.request.post_data or '{}')
        data['requests'].append((path, payload))
        if path == '/api/session': result = {'csrf': 'synthetic-csrf', 'support': '请通过原购卡渠道联系商家', 'operator': {'username': 'operator', 'mfa_fresh': True} if data['logged_in'] else None}
        elif path == '/api/redemption/state': result = {'order': order} if data['receipt'] else {}
        elif path == '/api/redemption/verify':
            if data['bad_code']:
                return route.fulfill(status=400, json={'error': '卡密无效、已使用或已过期。'})
            result = {'card': card}
        elif path == '/api/redemption/preview': result = {'account': account}
        elif path == '/api/redemption/submit':
            assert payload['session_json'] == SESSION and payload['consent'] is True
            data['receipt'] = True
            result = {'order': order}
        elif path == '/api/admin/login':
            if data['bad_login']:
                return route.fulfill(status=401, json={'error': '管理员账号、密码或动态验证码错误。'})
            assert payload['totp'] == '123456'
            data['logged_in'] = True
            result = {'operator': {'username': 'operator', 'mfa_fresh': True}}
        elif path == '/api/ops/dashboard':
            selected = parse_qs(url.query).get('status', [''])[0]
            items = [item for item in data['orders'] if not selected or item['status'] == selected]
            result = {'orders': {'items': items, 'pages': 1, 'page': 1}, 'cards': {'items': [card], 'pages': 1, 'page': 1},
                      'agent_connected': True, 'stats': {'queued': 1, 'processing': 0, 'unused_cards': 1,
                      'sales_cents': 9900, 'cost_cents': 8666, 'profit_cents': 1234, 'unrecorded': 1}}
        elif path == '/api/ops/cards/generate':
            if route.request.method == 'GET':
                result = {'items': [{'id': 'synthetic-product', 'name': RAW_PLAN, 'sale_cents': 1234}]}
            else:
                assert payload['product_id'] == 'synthetic-product'
                assert payload['sale_cents'] == 1234
                assert 'plan' not in payload and 'face_cents' not in payload
                result = {'card': card | {'face_cents': 1234}, 'code': 'AR-' + 'F' * 40}
        elif path == '/api/ops/products': result = {'items': []}
        elif path == '/api/ops/browser/pair/list': result = {'pairings': []}
        elif path.endswith('/address'):
            if data.get('bad_address'):
                return route.fulfill(status=502, json={'error': '地址暂时获取失败，请稍后重试。'})
            result = {'address': {'street': '123 Example St', 'city': 'Portland', 'state': 'OR', 'state_full': 'Oregon', 'postal_code': '97205'}}
        elif path.endswith('/geoip'):
            if data.get('bad_geo'):
                return route.fulfill(status=502, json={'error': '账单 IP 归属地查询失败，请稍后重试。'})
            result = {'geo': {'country_code': 'PH', 'country': 'Philippines', 'region': 'National Capital Region',
                              'city': 'Manila', 'isp': 'Synthetic Telecom'}}
        elif path.endswith('/transition'):
            expected_cost = 1250 if payload['action'] == 'set_cost' else 1234
            assert payload['cost_cents'] == expected_cost and payload['version'] == order['version']
            order.update(status='succeeded', cost_cents=expected_cost, payment_reference='synthetic-receipt',
                         profit_cents=9900 - expected_cost, version=order['version'] + 1)
            result = {'order': order}
        elif path == '/api/ops/orders/batch-close':
            assert payload['confirmed'] is True and len(payload['orders']) == 2
            assert all(item['version'] == 1 for item in payload['orders'])
            selected = {item['id'] for item in payload['orders']}
            for item in data['orders']:
                if item['id'] in selected:
                    item.update(status='closed', credential_available=False)
            result = {'closed': 2, 'failed': 0, 'results': [{'id': item['id'], 'ok': True} for item in payload['orders']]}
        elif path == '/api/ops/orders/' + order['id']: result = {'order': order}
        else: raise AssertionError(path)
        return route.fulfill(json=result)

    page.on('pageerror', lambda error: data['errors'].append(str(error)))
    page.route('**/*', route_request)
    page.goto(BASE + ('/admin' if admin else '/redeem') + '?lang=' + language)
    return context, page, data, order


def no_chinese(page, selector, language):
    if language == 'zh-CN': return
    text = page.locator(selector).inner_text().replace(RAW_PLAN, '').replace(RAW_NOTE, '')
    assert not re.search(r'[\u3400-\u9fff]', text), (language, text)


def layout(page):
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'horizontal page overflow'


with sync_playwright() as p:
    browser = p.chromium.launch(channel='chrome', headless=True)
    for language, locale in zip(LANGUAGES, LOCALES):
        context, page, data, order = fixture_page(browser, language, locale)
        page.locator('#card-form').wait_for()
        assert page.locator('html').get_attribute('lang') == language
        assert page.locator('html').get_attribute('dir') == ('rtl' if language == 'fa' else 'ltr')
        no_chinese(page, '#app', language)
        page.locator('[data-action=contact-support]').click()
        expect(page.locator('#language-select')).to_be_disabled()
        no_chinese(page, '#modal', language)
        links = page.locator('.contact-card a')
        assert links.count() == 5
        expected_links = ['mqqapi://card/show_pslcard?src_type=internal&version=1&uin=123456789&card_type=group&source=qrcode', 'https://wpa.qq.com/msgrd?v=3&uin=987654321&site=qq&menu=yes', 'https://t.me/ExampleSupport', 'https://t.me/ExampleChannel', 'https://wa.me/15550100000']
        assert links.evaluate_all('(nodes)=>nodes.map(el=>el.getAttribute("href"))') == expected_links
        for contact_id, value in [('qq-group','123456789'),('qq-person','987654321'),('telegram','@ExampleSupport'),('channel','@ExampleChannel'),('whatsapp','+1 555 010 0000')]:
            page.locator(f'[data-contact={contact_id}]').click()
            expect(page.locator('#modal-content .toast').last).to_be_visible()
            assert page.evaluate('navigator.clipboard.readText()') == value
        for width in (1280, 390):
            page.set_viewport_size({'width': width, 'height': 1000})
            layout(page)
            page.screenshot(path=f'/tmp/agentrecharge-contacts-{language}-{width}.png', full_page=True)
        page.locator('#modal [data-action=close]').click()
        for width in (1280, 390):
            page.set_viewport_size({'width': width, 'height': 1000})
            layout(page)
            page.screenshot(path=f'/tmp/agentrecharge-i18n-{language}-{width}.png', full_page=True)
        data['bad_code'] = True
        page.locator('[name=code]').fill('AR-' + 'A' * 40)
        page.locator('#card-form [type=submit]').click()
        page.locator('[data-error] .notice').wait_for()
        no_chinese(page, '[data-error]', language)
        data['bad_code'] = False
        page.locator('#card-form [type=submit]').click()
        page.locator('#session-json').wait_for()
        page.locator('#session-json').fill(SESSION)
        page.locator('[data-action=parse]').click()
        page.locator('[name=consent]').check()
        no_chinese(page, '#app', language)
        next_language = LANGUAGES[(LANGUAGES.index(language) + 1) % len(LANGUAGES)]
        page.locator('#language-select').select_option(next_language)
        assert page.locator('#session-json').input_value() == SESSION
        assert page.locator('[name=consent]').is_checked()
        expect(page.locator('#submit-session')).to_be_enabled()
        assert page.evaluate('Object.keys(localStorage)') == ['agentrecharge-language']
        page.locator('#language-select').select_option(language)
        page.locator('#submit-session').click()
        page.locator('[data-action=refresh-result]').wait_for()
        for status in ('processing', 'succeeded', 'refund_pending', 'refunded', 'closed'):
            order['status'] = status
            page.locator('[data-action=refresh-result]').click()
            expected = page.evaluate('(status)=>I18N.t(({processing:"处理中",succeeded:"充值完成",refund_pending:"待退款",refunded:"已退款",closed:"已关闭"})[status])', status)
            expect(page.locator('.wizard-content h2')).to_have_text(expected)
            no_chinese(page, '#app', language)
        order['note'] = RAW_NOTE
        page.locator('[data-action=refresh-result]').click()
        expect(page.locator('.wizard-content .notice')).to_have_text(RAW_NOTE)
        assert page.locator('#app script').count() == 0
        page.goto(BASE + '/redeem')
        page.locator('[data-action=refresh-result]').wait_for()
        assert page.locator('html').get_attribute('lang') == language
        assert not data['errors'], data['errors']
        context.close()

        context, page, data, order = fixture_page(browser, language, locale, admin=True)
        page.locator('#admin-login').wait_for()
        no_chinese(page, '#app', language)
        page.locator('[name=username]').fill('operator')
        page.locator('[name=password]').fill('synthetic-password')
        page.locator('[name=totp]').fill('۱۲۳۴۵۶' if language == 'fa' else '123456')
        data['bad_login'] = True
        page.locator('#admin-login [type=submit]').click()
        page.locator('[data-error] .notice').wait_for()
        no_chinese(page, '[data-error]', language)
        data['bad_login'] = False
        page.locator('#admin-login [type=submit]').click()
        page.locator('[data-action=order]').wait_for()
        no_chinese(page, '#app', language)
        page.locator('#admin-nav [data-section=overview]').click()
        expect(page.locator('#admin-nav [data-section=overview]')).to_have_attribute('aria-current', 'page')
        expect(page.locator('.profit-metric strong')).to_contain_text('12' if language != 'fa' else '۱۲')
        no_chinese(page, '#admin-shell', language)
        if language == 'zh-CN':
            page.screenshot(path='/tmp/agentrecharge-admin-overview.png', full_page=True)
        page.locator('#admin-nav [data-section=cards]').click()
        page.locator('[data-action=generate]').click()
        expect(page.locator('#language-select')).to_be_disabled()
        no_chinese(page, '#modal', language)
        page.locator('#generate-form [name=product_id]').select_option('synthetic-product')
        expect(page.locator('#generate-form [name=face]')).to_have_value('12.34')
        expect(page.locator('#generate-form [name=face]')).to_have_attribute('readonly', '')
        page.locator('#generate-form [type=submit]').click()
        expect(page.locator('#code-output')).to_have_text('AR-' + 'F' * 40)
        no_chinese(page, '#modal', language)
        page.locator('#code-saved').check()
        page.locator('[data-action=close]').last.click()
        expect(page.locator('#language-select')).to_be_enabled()
        data['bad_address'] = True
        data['bad_geo'] = True
        order['session_regions'] = {'country': 'PH', 'region': 'Metro Manila', 'area': 'Manila',
                                    'ip': '61.245.11.124', 'ua': 'Example Browser/1.0'}
        page.locator('#admin-nav [data-section=orders]').click()
        page.locator('[data-action=order]').click()
        source_label = page.evaluate('I18N.t("Session 附带，未核实")')
        ip_row = page.locator('.detail-row').filter(has=page.get_by_text(page.evaluate('I18N.t("账单IP")'), exact=True))
        expect(ip_row.locator('strong')).to_contain_text('61.245.11.124')
        country_row = page.locator('.detail-row').filter(has=page.get_by_text(page.evaluate('I18N.t("账单国家")'), exact=True))
        expect(country_row.locator('strong')).to_have_text(f'PH ({source_label})')
        city_row = page.locator('.detail-row').filter(has=page.get_by_text(page.evaluate('I18N.t("账单城市")'), exact=True))
        expect(city_row.locator('strong')).to_have_text(f'Metro Manila / Manila ({source_label})')
        page.locator('[data-action=retry-address]').wait_for()
        page.locator('#language-select').select_option(next_language)
        expected_error = page.evaluate('I18N.t("地址暂时获取失败，请稍后重试。")')
        expect(page.locator('[data-action=retry-address]').locator('..').locator('[role=alert]')).to_have_text(expected_error)
        expect(page.locator('[data-action=retry-geo]')).to_have_text(page.evaluate('I18N.t("重新查询账单 IP 归属地")'))
        page.locator('#language-select').select_option(language)
        data['bad_address'] = False
        page.locator('[data-action=retry-address]').click()
        page.locator('[data-action=copy-address]').wait_for()
        data['bad_geo'] = False
        page.locator('[data-action=retry-geo]').click()
        expect(ip_row.locator('strong')).to_have_text('61.245.11.124 (Synthetic Telecom)')
        expect(country_row.locator('strong')).to_have_text(f'PH ({source_label})')
        no_chinese(page, '#app', language)
        for width in (1280, 390):
            page.set_viewport_size({'width': width, 'height': 1000})
            layout(page)
            page.screenshot(path=f'/tmp/agentrecharge-admin-i18n-{language}-{width}.png', full_page=True)
        page.locator('[data-action=assistant-help]').click()
        assert page.locator('#modal pre').filter(has_text=COMMAND).inner_text() == COMMAND
        no_chinese(page, '#modal', language)
        page.locator('#modal [data-action=close]').click()
        page.locator('[data-op=complete]').click()
        no_chinese(page, '#modal', language)
        page.locator('[name=cost]').fill('۱۲٫۳۴' if language == 'fa' else '12.34')
        page.locator('[name=reference]').fill('synthetic-receipt')
        page.locator('[name=confirmed]').check()
        page.locator('#transition-form [type=submit]').click()
        page.locator('#modal').wait_for(state='hidden')
        no_chinese(page, '#app', language)
        page.locator('[data-op=set_cost]').click()
        page.locator('[name=cost]').fill('12.50')
        page.locator('[name=confirmed]').check()
        page.locator('#transition-form [type=submit]').click()
        page.locator('#modal').wait_for(state='hidden')
        for number in (2, 3):
            data['orders'].append(order | {'id': f'{number:08}-1111-4111-8111-111111111111', 'status': 'queued', 'version': 1})
        page.locator('[data-action=back-orders]').click()
        page.locator('#select-page-orders').check()
        expect(page.locator('#selected-orders-count')).to_have_text('2')
        page.locator('[data-action=batch-close]').click()
        no_chinese(page, '#modal', language)
        page.locator('#batch-close-form [name=confirmed]').check()
        page.locator('#batch-close-form button[type=submit]').click()
        page.locator('#modal').wait_for(state='hidden')
        page.locator('#status-filter').select_option('closed')
        expect(page.locator('tbody tr')).to_have_count(2)
        expect(page.locator('[data-order-id]')).to_have_count(0)
        page.locator('#admin-nav [data-section=products]').click()
        expect(page.locator('#admin-nav [data-section=products]')).to_have_attribute('aria-current', 'page')
        expect(page.locator('#catalog-table')).to_be_visible()
        no_chinese(page, '.admin-shell', language)
        layout(page)
        assert not data['errors'], data['errors']
        context.close()
        print('UI passed:', language, 'public/admin, errors, form preservation, numbers, modal protection, mobile/desktop')
    browser.close()
