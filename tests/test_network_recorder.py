import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from scripts.fulfillment_browser import PaymentContext
from scripts.network_recorder import (
    MASK, NavigationGuard, NetworkRecorder, export_har, mask_text,
)


def fake_response(url='https://chatgpt.com/backend-api/payments/checkout/confirm',
                  status=200, body=b'{"detail":"synthetic"}',
                  content_type='application/json', post_data=None):
    request = SimpleNamespace(
        method='POST', url=url,
        headers={'content-type': 'application/json', 'cookie': 'synthetic=secret',
                 'authorization': 'Bearer synthetic'},
        post_data=post_data, resource_type='fetch',
        timing={'startTime': 0, 'responseEnd': 42}, failure=None)
    return SimpleNamespace(
        status=status, status_text='OK', request=request,
        headers={'content-type': content_type, 'content-length': str(len(body))},
        body=lambda: body)


class MaskTests(SimpleTestCase):
    def test_card_number_and_cvc_are_masked_but_diagnostics_survive(self):
        body = ('payment_method_data[card][number]=4242424242424242'
                '&payment_method_data[card][cvc]=123'
                '&payment_method_data[billing_details][address][country]=PH'
                '&checkout_session_id=oaics_synthetic')
        masked = mask_text(body)
        self.assertNotIn('4242424242424242', masked)
        self.assertNotIn('cvc]=123', masked)
        self.assertIn('cvc]=' + MASK, masked)
        self.assertIn('country]=PH', masked)
        self.assertIn('checkout_session_id=oaics_synthetic', masked)

    def test_json_payload_and_threaded_card_number_are_masked(self):
        payload = '{"number":"4242 4242 4242 4242","cvc":"987","plan":"plus"}'
        masked = mask_text(payload)
        self.assertNotIn('4242', masked)
        self.assertNotIn('987', masked)
        self.assertIn('"plan":"plus"', masked)

    def test_non_card_digit_runs_are_preserved(self):
        text = 'ts=2026-11-23T04:47:16Z&request_id=1234567890123'
        self.assertEqual(mask_text(text), text)

    def test_token_fields_are_masked(self):
        payload = ('{"accessToken":"eyJhbGciOi.synthetic.jwt","refreshToken":"rt_synthetic",'
                   '"sessionToken":"st_synthetic","plan":"plus"}')
        masked = mask_text(payload)
        self.assertNotIn('eyJhbGciOi', masked)
        self.assertNotIn('rt_synthetic', masked)
        self.assertNotIn('st_synthetic', masked)
        self.assertIn('"plan":"plus"', masked)


class RecorderTests(SimpleTestCase):
    def test_records_responses_with_private_file_and_masked_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = NetworkRecorder(Path(directory) / 'logs', 'order-1')
            self.assertIsNone(recorder.path)  # 只有首个事件才创建文件。
            recorder.record(fake_response(
                post_data='payment_method_data[card][number]=4242424242424242&country=PH'))
            path = recorder.path
            self.assertTrue(path.is_file())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            record = json.loads(path.read_text(encoding='utf-8').splitlines()[0])
            self.assertEqual(record['type'], 'response')
            self.assertEqual(record['response']['status'], 200)
            self.assertEqual(record['request']['headers']['cookie'], MASK)
            self.assertEqual(record['request']['headers']['authorization'], MASK)
            self.assertNotIn('4242424242424242', record['request']['post_data'])
            self.assertEqual(record['response']['content']['text'], '{"detail":"synthetic"}')

    def test_binary_and_event_stream_bodies_are_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = NetworkRecorder(Path(directory) / 'logs', 'order-2')
            recorder.record(fake_response(content_type='image/png', body=b'\x89PNG'))
            recorder.record(fake_response(content_type='text/event-stream', body=b'data: x\n\n'))
            records = [json.loads(line) for line in recorder.path.read_text().splitlines()]
            self.assertNotIn('text', records[0]['response']['content'])
            self.assertNotIn('text', records[1]['response']['content'])

    def test_export_har_builds_standard_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = NetworkRecorder(Path(directory) / 'logs', 'order-3')
            recorder.record(fake_response(post_data='country=PH&card[number]=4242424242424242'))
            output = Path(directory) / 'order.har'
            count = export_har([recorder.path], output)
            self.assertEqual(count, 1)
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            har = json.loads(output.read_text(encoding='utf-8'))
            entry = har['log']['entries'][0]
            self.assertEqual(entry['request']['method'], 'POST')
            self.assertIn('/checkout/confirm', entry['request']['url'])
            self.assertEqual(entry['response']['status'], 200)
            self.assertEqual(entry['response']['content']['text'], '{"detail":"synthetic"}')
            self.assertNotIn('4242424242424242', entry['request']['postData']['text'])


class NavigationGuardTests(SimpleTestCase):
    def test_only_refresh_account_navigation_is_blocked(self):
        self.assertTrue(NavigationGuard.is_blocked_navigation(
            'https://chatgpt.com/?refresh_account=true'))
        self.assertFalse(NavigationGuard.is_blocked_navigation('https://chatgpt.com/'))
        self.assertFalse(NavigationGuard.is_blocked_navigation(
            'https://chatgpt.com/backend-api/payments/checkout/confirm'))

    def test_guard_routes_marker_and_closes_cleanly(self):
        context = MagicMock()
        guard = NavigationGuard(context)
        context.route.assert_called_once()
        pattern = context.route.call_args.args[0]
        self.assertIn('refresh_account', pattern)
        guard.close()
        context.unroute.assert_called_once()

    def test_env_can_disable_guard(self):
        context = MagicMock()
        with patch.dict(os.environ, {'ASSISTANT_BLOCK_NAVIGATION': '0'}):
            guard = NavigationGuard(context)
        context.route.assert_not_called()
        guard.close()


class PaymentContextRecordingTests(SimpleTestCase):
    def record_handler(self, context, recorder):
        for call in context.on.call_args_list:
            if (call.args and call.args[0] == 'response'
                    and getattr(call.args[1], '__self__', None) is recorder):
                return call.args[1]
        return None

    def test_recording_starts_per_order_and_stops(self):
        context = MagicMock()
        payment = PaymentContext(context)
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {'ASSISTANT_NETWORK_LOG_DIR': directory}):
                recorder = payment.start_recording('order-abc')
                handler = self.record_handler(context, recorder)
                self.assertIsNotNone(handler)
                handler(fake_response())
                self.assertTrue(recorder.path.is_file())
                payment.stop_recording()
        context.remove_listener.assert_any_call('response', handler)
        self.assertIsNone(payment.recorder)

    def test_kill_switch_skips_recording(self):
        context = MagicMock()
        payment = PaymentContext(context)
        with patch.dict(os.environ, {'ASSISTANT_NETWORK_LOG': '0'}):
            self.assertIsNone(payment.start_recording('order-def'))
        self.assertIsNone(payment.recorder)
        self.assertFalse(any(
            isinstance(getattr(call.args[1], '__self__', None), NetworkRecorder)
            for call in context.on.call_args_list
            if call.args and call.args[0] == 'response'))
