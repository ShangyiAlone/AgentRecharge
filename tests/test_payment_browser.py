import json
import tempfile
import sys
import types
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from scripts.fulfillment_browser import (
    PaymentBrowser, PaymentContext, google_host, open_order,
    main, payment_profile_lock, prepare_payment_profile, run, NativeChrome, setup_payment_browser,
)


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


class PaymentCommandTests(SimpleTestCase):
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

    def test_payment_run_waits_for_first_order_to_finish_before_claiming_again(self):
        factory, modules = self.playwright_module()
        job = {'id': 'synthetic-launch', 'order_id': 'synthetic-order',
               'email': 'friend@example.test', 'account_id': 'synthetic-account',
               'sessionToken': 'synthetic-session',
               'expires': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
        api, browser, context, page = MagicMock(), MagicMock(), MagicMock(), MagicMock()
        browser.new_context.return_value = context
        context.new_page.return_value = page
        context.pages = [page]
        page.evaluate.return_value = {'email': job['email'], 'account_id': job['account_id']}
        page.url = 'https://chatgpt.com/settings/billing'
        events = []

        def request(path, data=None):
            events.append(path)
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
                patch('builtins.input', return_value='synthetic-operator'), \
                patch('scripts.fulfillment_browser.getpass.getpass', return_value='synthetic-credential'), \
                patch('scripts.fulfillment_browser.payment_profile_lock', return_value=nullcontext(Path('/synthetic-profile'))), \
                patch('scripts.fulfillment_browser.PaymentBrowser', return_value=browser), \
                patch('builtins.print'):
            with self.assertRaises(KeyboardInterrupt):
                run(api, 'payment')
        browser.new_context.assert_called_once()
        context.close.assert_called()
        browser.close.assert_called_once()
        heartbeat = events.index('ops/browser/heartbeat')
        claims = [index for index, path in enumerate(events) if path == 'ops/browser/claim']
        self.assertEqual(len(claims), 2)
        self.assertLess(claims[0], heartbeat)
        self.assertLess(heartbeat, claims[1])

    def test_identity_mismatch_cleans_persistent_context(self):
        raw = MagicMock()
        raw.new_page.return_value.evaluate.return_value = {'email': 'wrong@example.test', 'account_id': 'other'}
        browser = MagicMock()
        browser.new_context.return_value = PaymentContext(raw)
        job = {'email': 'expected@example.test', 'account_id': 'expected',
               'sessionToken': 'synthetic-session',
               'expires': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
        with self.assertRaises(ValueError):
            open_order(browser, job)
        raw.new_cdp_session.return_value.send.assert_any_call(
            'Storage.clearDataForOrigin', {'origin': 'https://chatgpt.com', 'storageTypes': 'all'})
        raw.close.assert_called_once()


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
