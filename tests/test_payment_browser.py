import json
import os
import tempfile
import sys
import types
import urllib.error
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, call, patch

from django.test import SimpleTestCase

from scripts.fulfillment_browser import (
    ApiError, OrderOpenError, PaymentBrowser, PaymentContext, google_host, open_order,
    main, payment_profile_lock, prepare_payment_profile, run, NativeChrome, setup_payment_browser, startup_request,
    forbid_saving_payment, without_saved_payment,
)


class PaymentSavingTests(SimpleTestCase):
    def test_confirm_body_never_saves_the_card(self):
        body = json.dumps({'checkout_session_id': 'oaics_synthetic', 'confirm_token': 'ctoken_synthetic',
                           'save_payment_method_for_reuse': True})
        payload = json.loads(without_saved_payment(body))
        self.assertFalse(payload['save_payment_method_for_reuse'])
        self.assertEqual(payload['confirm_token'], 'ctoken_synthetic')
        self.assertEqual(payload['checkout_session_id'], 'oaics_synthetic')

    def test_confirm_body_gets_explicit_false_when_flag_is_missing(self):
        payload = json.loads(without_saved_payment(json.dumps({'checkout_session_id': 'oaics_synthetic'})))
        self.assertIs(payload['save_payment_method_for_reuse'], False)

    def test_non_json_body_is_untouched(self):
        self.assertEqual(without_saved_payment('a=1&b=2'), 'a=1&b=2')
        self.assertIsNone(without_saved_payment(None))

    def test_context_route_rewrites_every_confirm(self):
        context = MagicMock()
        forbid_saving_payment(context)
        pattern, handler = context.route.call_args.args
        self.assertIn('/backend-api/payments/checkout/confirm', pattern)
        route = MagicMock()
        route.request.post_data = json.dumps(
            {'checkout_session_id': 'oaics_synthetic', 'save_payment_method_for_reuse': True})
        handler(route)
        sent = json.loads(route.continue_.call_args.kwargs['post_data'])
        self.assertIs(sent['save_payment_method_for_reuse'], False)
        self.assertEqual(sent['checkout_session_id'], 'oaics_synthetic')


class PaymentProfileTests(SimpleTestCase):
    def test_profile_is_private_and_cannot_be_opened_twice(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory) / 'payment'
            with payment_profile_lock(profile):
                self.assertEqual(profile.stat().st_mode & 0o777, 0o700)
                with self.assertRaises(ValueError):
                    with payment_profile_lock(profile):
                        self.fail('duplicate profile lock')
            with payment_profile_lock(profile):
                pass

    def test_symlink_cannot_reuse_another_chrome_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            alias = Path(directory) / 'alias'
            alias.symlink_to(directory)
            with self.assertRaises(ValueError):
                with payment_profile_lock(alias):
                    self.fail('symlink profile accepted')

    def test_startup_keeps_local_preferences_without_restoring_customer_tabs(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory)
            prepare_payment_profile(profile)
            preferences = profile / 'Default' / 'Preferences'
            data = json.loads(preferences.read_text())
            data['autofill'] = {'credit_card_enabled': True}
            data['session']['restore_on_startup'] = 1
            preferences.write_text(json.dumps(data))
            prepare_payment_profile(profile)
            data = json.loads(preferences.read_text())
            self.assertTrue(data['autofill']['credit_card_enabled'])
            self.assertEqual(data['session']['restore_on_startup'], 5)
            self.assertEqual(data['session']['startup_urls'], [])
            self.assertEqual(preferences.stat().st_mode & 0o777, 0o600)


class PaymentContextTests(SimpleTestCase):
    def test_cleanup_preserves_google_and_clears_order_sites(self):
        context = MagicMock()
        old, blank = MagicMock(), context.new_page.return_value
        context.pages = [old, blank]
        context.cookies.return_value = [
            {'name': 'synthetic-google', 'domain': '.google.com', 'path': '/'},
            {'name': 'synthetic-session', 'domain': '.chatgpt.com', 'path': '/'},
            {'name': 'synthetic-checkout', 'domain': 'checkout.stripe.com', 'path': '/'},
        ]
        payment = PaymentContext(context)
        payment._record_origin(MagicMock(url='https://example.test/checkout?synthetic=1'))
        payment.clear_order_data()
        old.close.assert_called_once()
        blank.close.assert_not_called()
        cleared = [call.kwargs['domain'] for call in context.clear_cookies.call_args_list]
        self.assertEqual(cleared, ['.chatgpt.com', 'checkout.stripe.com'])
        session = context.new_cdp_session.return_value
        commands = session.send.call_args_list
        origins = [call.args[1]['origin'] for call in commands if call.args[0] == 'Storage.clearDataForOrigin']
        self.assertIn('https://chatgpt.com', origins)
        self.assertIn('https://checkout.stripe.com', origins)
        self.assertIn('https://example.test', origins)
        self.assertFalse(any('google.com' in origin for origin in origins))
        session.detach.assert_called_once()

    def test_google_allowlist_checks_domain_boundary(self):
        for domain in ['google.com', '.google.com', 'accounts.google.com', 'pay.google.com', 'www.google.com.hk']:
            self.assertTrue(google_host(domain))
        for domain in ['google.com.example.test', 'notgoogle.com', 'chatgpt.com', 'stripe.com']:
            self.assertFalse(google_host(domain))

    def test_cleanup_error_still_closes_browser(self):
        context = MagicMock()
        context.new_cdp_session.return_value.send.side_effect = RuntimeError('synthetic failure')
        payment = PaymentContext(context)
        with self.assertRaises(RuntimeError):
            payment.close()
        context.close.assert_called_once()
        self.assertTrue(payment.closed)
        payment.close()
        context.close.assert_called_once()

    @patch('scripts.fulfillment_browser.NativeChrome')
    def test_payment_context_is_serial_and_connects_only_owned_browser(self, native):
        chromium = MagicMock()
        raw = chromium.connect_over_cdp.return_value.contexts[0]
        raw.cookies.return_value = []
        native.return_value.endpoint.return_value = 'ws://127.0.0.1:12345/devtools/browser/synthetic'
        browser = PaymentBrowser(chromium, Path('/synthetic-profile'))
        first = browser.new_context()
        with self.assertRaises(ValueError):
            browser.new_context()
        native.return_value.start.assert_called_once_with(debugging=True)
        chromium.connect_over_cdp.assert_called_once_with(
            native.return_value.endpoint.return_value, timeout=20000)
        first.close()
        native.return_value.close.assert_called()
        second = browser.new_context()
        self.assertIsNot(first, second)
        self.assertEqual(chromium.connect_over_cdp.call_count, 2)

    @patch('scripts.fulfillment_browser.NativeChrome')
    def test_startup_cleanup_failure_blocks_cookie_injection_and_reuse(self, native):
        chromium = MagicMock()
        raw = chromium.connect_over_cdp.return_value.contexts[0]
        raw.new_cdp_session.return_value.send.side_effect = RuntimeError('synthetic failure')
        browser = PaymentBrowser(chromium, Path('/synthetic-profile'))
        with self.assertRaises(RuntimeError):
            browser.new_context()
        raw.add_cookies.assert_not_called()
        native.return_value.close.assert_called_once()
        with self.assertRaises(ValueError):
            browser.new_context()

    @patch('scripts.fulfillment_browser.NativeChrome')
    def test_release_cleans_data_and_keeps_chrome_for_the_next_order(self, native):
        chromium = MagicMock()
        raw = chromium.connect_over_cdp.return_value.contexts[0]
        raw.cookies.return_value = []
        native.return_value.endpoint.return_value = 'ws://127.0.0.1:12345/devtools/browser/synthetic'
        native.return_value.process.poll.return_value = None
        browser = PaymentBrowser(chromium, Path('/synthetic-profile'))
        first = browser.new_context()
        browser.release(first)
        self.assertIsNone(browser.active)
        raw.new_cdp_session.return_value.send.assert_any_call(
            'Storage.clearDataForOrigin', {'origin': 'https://chatgpt.com', 'storageTypes': 'all'})
        native.return_value.close.assert_not_called()  # The window stays open.
        second = browser.new_context()
        self.assertIs(second, first)  # Same open Chrome, no relaunch.
        self.assertEqual(chromium.connect_over_cdp.call_count, 1)
        native.return_value.start.assert_called_once_with(debugging=True)
        browser.close()

    @patch('scripts.fulfillment_browser.NativeChrome')
    def test_release_ignores_foreign_context_and_blocks_concurrent_orders(self, native):
        chromium = MagicMock()
        raw = chromium.connect_over_cdp.return_value.contexts[0]
        raw.cookies.return_value = []
        browser = PaymentBrowser(chromium, Path('/synthetic-profile'))
        browser.release(MagicMock())  # Not the active context: no-op.
        self.assertIsNone(browser.active)
        first = browser.new_context()
        with self.assertRaises(ValueError):
            browser.new_context()
        browser.release(first)
        self.assertIsNone(browser.active)

    @patch('scripts.fulfillment_browser.NativeChrome')
    def test_reuse_falls_back_to_relaunch_when_chrome_exits(self, native):
        chromium = MagicMock()
        raw = chromium.connect_over_cdp.return_value.contexts[0]
        raw.cookies.return_value = []
        native.return_value.endpoint.return_value = 'ws://127.0.0.1:12345/devtools/browser/synthetic'
        browser = PaymentBrowser(chromium, Path('/synthetic-profile'))
        first = browser.new_context()
        browser.release(first)
        native.return_value.process.poll.return_value = 1  # Chrome was closed externally.
        second = browser.new_context()
        self.assertIsNot(first, second)
        self.assertEqual(chromium.connect_over_cdp.call_count, 2)
        self.assertEqual(native.return_value.start.call_count, 2)


class PaymentCommandTests(SimpleTestCase):
    def test_startup_reports_network_step_without_raw_error(self):
        api = MagicMock()
        api.request.side_effect = urllib.error.URLError(TimeoutError('synthetic private detail'))
        with self.assertRaisesMessage(SystemExit, '注册浏览器助手失败：连接超时。') as error:
            startup_request(api, '注册浏览器助手', 'ops/browser/register', {})
        self.assertNotIn('synthetic private detail', str(error.exception))

    def test_startup_preserves_login_http_status(self):
        api = MagicMock()
        api.request.side_effect = ApiError(401, '管理员账号、密码或动态验证码错误。')
        with self.assertRaises(ApiError) as error:
            startup_request(api, '管理员登录', 'admin/login', {})
        self.assertEqual(error.exception.status, 401)
        self.assertEqual(error.exception.message, '管理员登录失败：管理员账号、密码或动态验证码错误')

    def playwright_module(self):
        factory = MagicMock()
        module = types.ModuleType('playwright.sync_api')
        module.sync_playwright = factory
        return factory, {'playwright': types.ModuleType('playwright'), 'playwright.sync_api': module}

    def test_setup_does_not_require_server_or_admin_credentials(self):
        factory, modules = self.playwright_module()
        with patch.dict(sys.modules, modules), \
                patch('sys.argv', ['fulfillment_browser.py', '--setup-payment-browser']), \
                patch('scripts.fulfillment_browser.payment_profile_lock', return_value=nullcontext(Path('/synthetic-profile'))), \
                patch('scripts.fulfillment_browser.setup_payment_browser') as setup, \
                patch('scripts.fulfillment_browser.Api') as api:
            main()
        setup.assert_called_once_with(Path('/synthetic-profile'))
        factory.assert_not_called()
        api.assert_not_called()

    def test_session_options_change_run_modes(self):
        for option, session_only, diagnose in (('--session-only', True, False),
                                               ('--diagnose-session', False, True)):
            with self.subTest(option=option), \
                    patch('sys.argv', ['fulfillment_browser.py', '--server', 'https://example.test',
                                       '--browser-mode', 'payment', option]), \
                    patch('scripts.fulfillment_browser.Api') as api, \
                    patch('scripts.fulfillment_browser.run') as start:
                main()

                start.assert_called_once_with(api.return_value, 'payment', 'chrome', session_only=session_only,
                                              diagnose_session=diagnose)

    def test_payment_run_retries_transient_status_errors_without_closing(self):
        factory, modules = self.playwright_module()
        job = {'id': 'synthetic-launch', 'order_id': 'synthetic-order',
               'email': 'friend@example.test', 'account_id': 'synthetic-account',
               'sessionToken': 'synthetic-session',
               'expires': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
        api, browser, context, page = MagicMock(), MagicMock(), MagicMock(), MagicMock()
        api.server = 'https://example.test'
        browser.new_context.return_value = context
        context.pages = [page]
        page.evaluate.return_value = {'email': job['email'], 'account_id': job['account_id']}
        page.url = 'https://chatgpt.com/settings/billing'
        page.goto.return_value.status = 200
        page.get_by_text.return_value.filter.return_value.count.return_value = 0
        events = []

        def request(path, data=None):
            events.append(path)
            if path == 'ops/browser/pair/start':
                return {'pair_id': 'synthetic-pair', 'code': '543216'}
            if path == 'ops/browser/pair/wait':
                return {'status': 'approved', 'token': 'synthetic-agent-token', 'agent_id': 'synthetic-agent'}
            if path == 'ops/browser/claim':
                if events.count(path) == 1:
                    return {'job': dict(job)}
                raise KeyboardInterrupt()
            if path == 'ops/orders/synthetic-order':
                if events.count(path) == 1:
                    raise ApiError(502, 'synthetic outage')
                return {'order': {'credential_available': True, 'status': 'succeeded'}}
            return {}

        api.request.side_effect = request
        with patch.dict(sys.modules, modules), \
                tempfile.TemporaryDirectory() as home, \
                patch('scripts.fulfillment_browser.AGENT_TOKEN_PATH', os.path.join(home, 'agent-token.json')), \
                patch('scripts.fulfillment_browser.payment_profile_lock', return_value=nullcontext(Path('/synthetic-profile'))), \
                patch('scripts.fulfillment_browser.PaymentBrowser', return_value=browser), \
                patch('scripts.fulfillment_browser.time.sleep'), patch('builtins.print'):
            with self.assertRaises(KeyboardInterrupt):
                run(api, 'payment')
        # 502 后助手存活并完成本单；窗口走 release 而不是 close。
        browser.release.assert_called_once_with(context)
        context.close.assert_not_called()

    def test_payment_run_waits_for_first_order_to_finish_before_claiming_again(self):
        factory, modules = self.playwright_module()
        job = {'id': 'synthetic-launch', 'order_id': 'synthetic-order',
               'email': 'friend@example.test', 'account_id': 'synthetic-account',
               'sessionToken': 'synthetic-session',
               'expires': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
        api, browser, context, page = MagicMock(), MagicMock(), MagicMock(), MagicMock()
        api.server = 'https://example.test'
        browser.new_context.return_value = context
        context.new_page.return_value = page
        context.pages = [page]
        page.evaluate.return_value = {'email': job['email'], 'account_id': job['account_id']}
        page.url = 'https://chatgpt.com/settings/billing'
        page.goto.return_value.status = 200
        page.get_by_text.return_value.filter.return_value.count.return_value = 0
        events = []

        def request(path, data=None):
            events.append(path)
            if path == 'ops/browser/pair/start':
                return {'pair_id': 'synthetic-pair', 'code': '543216'}
            if path == 'ops/browser/pair/wait':
                return {'status': 'approved', 'token': 'synthetic-agent-token', 'agent_id': 'synthetic-agent'}
            if path == 'ops/browser/register':
                return {'agent_id': 'synthetic-agent'}
            if path == 'ops/browser/claim':
                if events.count(path) == 1:
                    return {'job': dict(job)}
                raise KeyboardInterrupt()
            if path == 'ops/orders/synthetic-order':
                return {'order': {'credential_available': True,
                                 'status': 'processing' if events.count(path) == 1 else 'succeeded'}}
            return {}

        api.request.side_effect = request
        with patch.dict(sys.modules, modules), \
                tempfile.TemporaryDirectory() as home, \
                patch('scripts.fulfillment_browser.AGENT_TOKEN_PATH', os.path.join(home, 'agent-token.json')), \
                patch('scripts.fulfillment_browser.payment_profile_lock', return_value=nullcontext(Path('/synthetic-profile'))), \
                patch('scripts.fulfillment_browser.PaymentBrowser', return_value=browser), \
                patch('scripts.fulfillment_browser.time.sleep'), patch('builtins.print'):
            with self.assertRaises(KeyboardInterrupt):
                run(api, 'payment')
        browser.new_context.assert_called_once()
        browser.release.assert_called_once_with(context)
        browser.close.assert_called_once()
        heartbeat = events.index('ops/browser/heartbeat')
        claims = [index for index, path in enumerate(events) if path == 'ops/browser/claim']
        self.assertEqual(len(claims), 2)
        self.assertLess(claims[0], heartbeat)
        self.assertLess(heartbeat, claims[1])

    def test_edge_relaunches_for_next_order_after_browser_disconnects(self):
        factory, modules = self.playwright_module()
        launch = factory.return_value.__enter__.return_value.chromium.launch
        first_browser, next_browser = MagicMock(), MagicMock()
        launch.side_effect = [first_browser, next_browser]
        jobs = iter([{'id': 'first-launch', 'order_id': 'first-order'},
                     {'id': 'next-launch', 'order_id': 'next-order'}])
        api = MagicMock()
        api.server = 'https://example.test'
        reports = []

        def request(path, data=None):
            if path == 'ops/browser/pair/start':
                return {'pair_id': 'synthetic-pair', 'code': '543216'}
            if path == 'ops/browser/pair/wait':
                return {'status': 'approved', 'token': 'synthetic-agent-token', 'agent_id': 'synthetic-agent'}
            if path == 'ops/browser/register':
                return {'agent_id': 'synthetic-agent'}
            if path == 'ops/browser/claim':
                job = next(jobs, None)
                if job is None:
                    raise KeyboardInterrupt()
                return {'job': job}
            if path == 'ops/browser/report':
                reports.append((data['launch_id'], data['status']))
            if path == 'ops/orders/next-order':
                return {'order': {'credential_available': True, 'status': 'processing'}}
            return {}

        api.request.side_effect = request
        first_browser.is_connected.return_value = False
        next_browser.is_connected.return_value = True
        expiry = (datetime.now(timezone.utc) + timedelta(hours=1)).timestamp()
        with patch.dict(sys.modules, modules), \
                tempfile.TemporaryDirectory() as home, \
                patch('scripts.fulfillment_browser.AGENT_TOKEN_PATH', os.path.join(home, 'agent-token.json')), \
                patch('scripts.fulfillment_browser.open_order', side_effect=[
                    (first_browser.new_context.return_value, expiry),
                    (next_browser.new_context.return_value, expiry),
                ]) as opened, patch('scripts.fulfillment_browser.time.sleep'), patch('builtins.print'):
            with self.assertRaises(KeyboardInterrupt):
                run(api, browser_channel='msedge')

        self.assertEqual(launch.call_args_list, [call(channel='msedge', headless=False)] * 2)
        self.assertEqual([args.args[0] for args in opened.call_args_list], [first_browser, next_browser])
        self.assertEqual(reports, [('first-launch', 'opened'), ('next-launch', 'opened')])
        next_browser.close.assert_called_once()

    def test_identity_mismatch_cleans_persistent_context_when_closed(self):
        raw = MagicMock()
        raw.new_page.return_value.evaluate.return_value = {'email': 'wrong@example.test', 'account_id': 'other'}
        browser = MagicMock()
        browser.new_context.return_value = PaymentContext(raw)
        job = {'email': 'expected@example.test', 'account_id': 'expected',
               'sessionToken': 'synthetic-session',
               'expires': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
        with self.assertRaises(ValueError) as caught:
            open_order(browser, job)
        # Failure no longer closes the window; the operator keeps it for manual work.
        context = caught.exception.context
        # Closing later (result registered in admin, or assistant exit) still cleans the profile.
        context.close()
        raw.new_cdp_session.return_value.send.assert_any_call(
            'Storage.clearDataForOrigin', {'origin': 'https://chatgpt.com', 'storageTypes': 'all'})
        raw.close.assert_called_once()

    def test_order_cookie_writes_nextauth_chunks_only_above_the_chunk_limit(self):
        cookie_name = '__Secure-next-auth.session-token'
        expiry = datetime.now(timezone.utc) + timedelta(hours=1)
        token = ('a' * 3933 + 'b' * 3933 + 'c' * 3933 + 'd' * 3933 + 'e' * 268)
        for length, sizes in ((3933, [3933]), (3934, [3933, 1]),
                              (16000, [3933, 3933, 3933, 3933, 268])):
            with self.subTest(length=length):
                raw = MagicMock()
                browser = MagicMock()
                browser.new_context.return_value = PaymentContext(raw)
                page = raw.new_page.return_value
                page.url = 'https://chatgpt.com/settings/billing'
                page.goto.return_value.status = 200
                page.get_by_text.return_value.filter.return_value.count.return_value = 0
                identity = {'email': 'order@example.test', 'account_id': 'synthetic-account'}
                page.evaluate.return_value = identity
                job = {**identity, 'sessionToken': token[:length], 'expires': expiry.isoformat()}

                open_order(browser, job)

                raw.add_cookies.assert_called_once()
                cookies = raw.add_cookies.call_args.args[0]
                names = [cookie_name] if len(sizes) == 1 else [
                    f'{cookie_name}.{index}' for index in range(len(sizes))]
                self.assertEqual([cookie['name'] for cookie in cookies], names)
                self.assertEqual([len(cookie['value']) for cookie in cookies], sizes)
                self.assertEqual(''.join(cookie['value'] for cookie in cookies), job['sessionToken'])
                for cookie in cookies:
                    options = {k: v for k, v in cookie.items() if k not in ('name', 'value')}
                    self.assertEqual(options, {'domain': '.chatgpt.com', 'path': '/', 'secure': True,
                                               'httpOnly': True, 'sameSite': 'Lax', 'expires': expiry.timestamp()})

    def test_checkout_failure_keeps_pricing_modal_for_manual_upgrade(self):
        identity = {'email': 'order@example.test', 'account_id': 'synthetic-account'}
        job = {**identity, 'sessionToken': 'synthetic-session',
               'expires': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
        browser = MagicMock()
        context = browser.new_context.return_value
        page = context.new_page.return_value
        page.url = 'https://chatgpt.com/#pricing'
        # The official pricing modal offers no upgrade button; the API path runs and fails.
        page.locator.return_value.first.is_visible.return_value = False
        page.get_by_role.return_value.first.wait_for.side_effect = RuntimeError('no button')
        page.goto.return_value.status = 200
        page.get_by_text.return_value.filter.return_value.count.return_value = 0
        page.evaluate.side_effect = [identity, {'http_status': 400, 'data': None, 'text': ''}]
        with patch.dict(os.environ, {'CHATGPT_BILLING_COUNTRY': 'US',
                                     'CHATGPT_BILLING_CURRENCY': 'USD'}):
            with self.assertRaisesRegex(OrderOpenError, '接口建单未成功') as caught:
                open_order(browser, job)
        self.assertIs(caught.exception.context, context)
        context.close.assert_not_called()
        # No billing-page navigation: the window stays on the official entry for manual work.
        self.assertEqual([call.args[0] for call in page.goto.call_args_list],
                         ['https://chatgpt.com/robots.txt', 'https://chatgpt.com/#pricing'])

    def test_official_upgrade_entry_rejections_keep_window(self):
        identity = {'email': 'order@example.test', 'account_id': 'synthetic-account'}
        job = {**identity, 'sessionToken': 'synthetic-session',
               'expires': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
        for status, prompt_count, message in ((403, 0, '官方升级入口返回 HTTP 403'),
                                              (200, 1, '升级入口要求重新登录')):
            with self.subTest(status=status, prompt_count=prompt_count, message=message):
                browser = MagicMock()
                context = browser.new_context.return_value
                page = context.new_page.return_value
                page.url = 'https://chatgpt.com/#pricing'
                page.goto.return_value.status = status
                page.get_by_text.return_value.filter.return_value.count.return_value = prompt_count
                page.evaluate.side_effect = [identity]

                with self.assertRaisesRegex(OrderOpenError, message) as caught:
                    open_order(browser, job)

                self.assertIs(caught.exception.context, context)
                context.close.assert_not_called()

    def test_session_only_opens_home_after_verifying_identity(self):
        identity = {'email': 'order@example.test', 'account_id': 'synthetic-account'}
        job = {**identity, 'sessionToken': 'synthetic-session',
               'expires': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
        browser = MagicMock()
        context = browser.new_context.return_value
        page = context.new_page.return_value
        page.url = 'https://chatgpt.com/'
        page.goto.return_value.status = 200
        page.get_by_text.return_value.filter.return_value.count.return_value = 0
        page.evaluate.return_value = identity

        with patch('builtins.print') as diagnostics:
            result, _ = open_order(browser, job, session_only=True, diagnose_session=True)

        self.assertIs(result, context)
        self.assertEqual([navigation.args[0] for navigation in page.goto.call_args_list],
                         ['https://chatgpt.com/robots.txt', 'https://chatgpt.com/'])
        browser_calls = [entry[0] for entry in page.mock_calls if entry[0] in ('goto', 'evaluate')]
        self.assertEqual(browser_calls, ['goto', 'evaluate', 'goto', 'evaluate'])
        logs = '\n'.join(entry.args[0] for entry in diagnostics.call_args_list)
        self.assertIn('订单账户身份核对通过', logs)
        self.assertIn('页面加载后账户仍匹配', logs)
        for value in (*identity.values(), job['sessionToken']):
            self.assertNotIn(value, logs)


class NativeChromeTests(SimpleTestCase):
    @patch('scripts.fulfillment_browser.chrome_executable', return_value='/synthetic/chrome')
    @patch('scripts.fulfillment_browser.subprocess.Popen')
    def test_manual_configuration_has_no_debugging_or_automation_flags(self, popen, executable):
        with tempfile.TemporaryDirectory() as directory:
            browser = NativeChrome(Path(directory))
            browser.start()
            args = popen.call_args.args[0]
            self.assertIn('chrome://settings/payments', args)
            self.assertIn(f'--user-data-dir={directory}', args)
            self.assertFalse(any('debugging' in arg or 'automation' in arg or 'disable-blink' in arg for arg in args))
            self.assertFalse(popen.call_args.kwargs.get('shell', False))

    @patch('scripts.fulfillment_browser.chrome_executable', return_value='/synthetic/chrome')
    @patch('scripts.fulfillment_browser.subprocess.Popen')
    def test_debugging_is_ephemeral_loopback_only_and_stale_endpoint_is_removed(self, popen, executable):
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory)
            endpoint_file = profile / 'DevToolsActivePort'
            endpoint_file.write_text('1\n/devtools/browser/stale')
            browser = NativeChrome(profile)
            browser.start(debugging=True)
            self.assertFalse(endpoint_file.exists())
            args = popen.call_args.args[0]
            self.assertIn('--remote-debugging-address=127.0.0.1', args)
            self.assertIn('--remote-debugging-port=0', args)
            browser.process.poll.return_value = None
            endpoint_file.write_text('12345\n/devtools/browser/synthetic-id')
            self.assertEqual(browser.endpoint(), 'ws://127.0.0.1:12345/devtools/browser/synthetic-id')
            browser.close()
            browser.process.terminate.assert_called_once()

    @patch('scripts.fulfillment_browser.NativeChrome')
    def test_manual_setup_stops_owned_process_without_importing_playwright(self, native):
        with patch('builtins.print'):
            setup_payment_browser(Path('/synthetic-profile'))
        native.return_value.start.assert_called_once_with()
        native.return_value.process.wait.assert_called_once()
        native.return_value.close.assert_called_once()
