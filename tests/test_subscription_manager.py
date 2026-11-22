import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from scripts.fulfillment_browser import PaymentContext, maybe_cancel_renewal
from scripts.subscription_manager import (
    BILLING_URL, cancel_after_payment, cancel_renewal, cancel_via_api,
    classify_billing_text, log_renewal,
)

ACTIVE_BILLING = (
    'ChatGPT Plus\nYour plan renews on Dec 23, 2026.\n'
    'Payment method\nVisa ••1535\nCancel plan'
)
CANCELED_BILLING = 'Your subscription cancels on Dec 23, 2026. Access until then.'
NO_SUBSCRIPTION = 'You do not have an active subscription.'
CANCEL_STEPS = [
    {'source': r'^cancel\s+(?:plan|subscription|renewal)$', 'label': 'Cancel plan',
     'text': 'Cancel plan?\nYour plan stays active until Dec 23, 2026.'},
    {'source': r'^cancel\s+(?:plan|subscription)$', 'label': 'Cancel plan',
     'text': CANCELED_BILLING},
]


class FakePage:
    """按「找到控件 → 点击 → 页面文案变化」的顺序模拟 Billing 页面。"""

    def __init__(self, text, steps=(), api=None):
        self.text = text
        self.steps = [dict(step, used=False) for step in steps]
        self.api = api or {}
        self.api_calls = []
        self.url = 'about:blank'
        self.pending = None
        self.clicks = []
        self.closed = False
        self.context = SimpleNamespace(pages=[self])

    def goto(self, url, wait_until=None, timeout=None):
        self.url = url

    def wait_for_timeout(self, milliseconds):
        pass

    def inner_text(self, selector, timeout=None):
        return self.text

    def evaluate(self, script, args):
        if '/subscriptions/cancel' in script:
            self.api_calls.append('cancel')
            return self.api.get('cancel')
        if '/subscriptions?' in script:
            self.api_calls.append('state')
            return self.api.get('state')
        source = args[0]
        for step in self.steps:
            if step['source'] == source and not step['used']:
                step['used'] = True
                self.pending = step
                return step['label']
        self.pending = None
        return None

    def click(self, selector, timeout=None):
        step = self.pending
        if step is None:
            raise RuntimeError('没有可点击的目标')
        self.pending = None
        self.clicks.append(step['label'])
        if step.get('text') is not None:
            self.text = step['text']

    def close(self):
        self.closed = True


class ClassifyBillingTests(SimpleTestCase):
    def test_billing_text_states(self):
        self.assertEqual(classify_billing_text(ACTIVE_BILLING), 'unknown')
        self.assertEqual(classify_billing_text(CANCELED_BILLING), 'already')
        self.assertEqual(classify_billing_text(NO_SUBSCRIPTION), 'not_needed')
        self.assertEqual(classify_billing_text(''), 'unknown')


class CancelRenewalTests(SimpleTestCase):
    def test_cancel_plan_and_confirm_turns_off_renewal(self):
        page = FakePage(ACTIVE_BILLING, steps=[
            {'source': r'^cancel\s+(?:plan|subscription|renewal)$', 'label': 'Cancel plan',
             'text': 'Cancel plan?\nYour plan stays active until Dec 23, 2026.'},
            {'source': r'^cancel\s+(?:plan|subscription)$', 'label': 'Cancel plan',
             'text': CANCELED_BILLING},
        ])
        result = cancel_renewal(page)
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual(page.url, BILLING_URL)
        self.assertEqual(page.clicks, ['Cancel plan', 'Cancel plan'])

    def test_already_scheduled_cancellation_is_not_clicked(self):
        page = FakePage(CANCELED_BILLING)
        result = cancel_renewal(page)
        self.assertEqual(result['status'], 'already')
        self.assertEqual(page.clicks, [])

    def test_account_without_subscription_needs_no_action(self):
        page = FakePage(NO_SUBSCRIPTION)
        result = cancel_renewal(page)
        self.assertEqual(result['status'], 'not_needed')
        self.assertEqual(page.clicks, [])

    def test_unknown_layout_stays_manual(self):
        page = FakePage(ACTIVE_BILLING)
        result = cancel_renewal(page)
        self.assertEqual(result['status'], 'manual')
        self.assertIn('Cancel plan', result['detail'])
        self.assertEqual(page.url, BILLING_URL)

    def test_navigation_failure_keeps_manual_result(self):
        page = MagicMock()
        page.goto.side_effect = RuntimeError('net::ERR_TIMED_OUT\nsecond line')
        result = cancel_renewal(page)
        self.assertEqual(result['status'], 'manual')
        self.assertIn('ERR_TIMED_OUT', result['detail'])

    def test_official_cancel_api_is_preferred(self):
        page = FakePage(ACTIVE_BILLING, api={
            'cancel': {'http_status': 200, 'text': '{"returned_amount":null}'},
            'state': {'http_status': 200, 'data': {
                'id': 'sub-1', 'is_active': True, 'will_renew': False,
                'cancellation_outcome': 'deactivate',
                'active_until': '2026-12-22T20:47:18Z',
                'entitlement': {'has_active_subscription': True}}},
        })
        result = cancel_renewal(page, account_id='acct-1')
        self.assertEqual(result['status'], 'cancelled')
        self.assertIn('2026-12-22', result['detail'])
        self.assertEqual(page.api_calls, ['cancel', 'state'])
        self.assertEqual(page.clicks, [])

    def test_cancellation_outcome_deactivate_is_enough(self):
        page = FakePage(ACTIVE_BILLING, api={
            'cancel': {'http_status': 200, 'text': '{}'},
            'state': {'http_status': 200, 'data': {
                'id': 'sub-1', 'cancellation_outcome': 'deactivate'}},
        })
        result = cancel_renewal(page, account_id='acct-1')
        self.assertEqual(result['status'], 'cancelled')
        self.assertNotIn('2026', result['detail'])

    def test_api_endpoint_change_falls_back_to_billing_buttons(self):
        page = FakePage(ACTIVE_BILLING, steps=CANCEL_STEPS,
                        api={'cancel': {'http_status': 404}})
        result = cancel_renewal(page, account_id='acct-1')
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual(page.api_calls, ['cancel'])
        self.assertEqual(page.clicks, ['Cancel plan', 'Cancel plan'])

    def test_api_success_but_renewal_still_on_needs_manual(self):
        page = FakePage(ACTIVE_BILLING, api={
            'cancel': {'http_status': 200, 'text': '{}'},
            'state': {'http_status': 200, 'data': {'id': 'sub-1', 'will_renew': True}},
        })
        result = cancel_renewal(page, account_id='acct-1')
        self.assertEqual(result['status'], 'manual')
        self.assertIn('仍显示自动续费', result['detail'])

    def test_api_skipped_without_account_id(self):
        page = FakePage(ACTIVE_BILLING, steps=CANCEL_STEPS)
        result = cancel_renewal(page)
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual(page.api_calls, [])

    def test_api_evaluation_error_falls_back(self):
        page = MagicMock()
        page.evaluate.side_effect = RuntimeError('page crashed')
        self.assertIsNone(cancel_via_api(page, 'acct-1'))


class CancelAfterPaymentTests(SimpleTestCase):
    def test_success_closes_temporary_tab_and_logs(self):
        page = FakePage(ACTIVE_BILLING, steps=[
            {'source': r'^cancel\s+(?:plan|subscription|renewal)$', 'label': 'Cancel plan',
             'text': 'Cancel plan?\nYour plan stays active until Dec 23, 2026.'},
            {'source': r'^cancel\s+(?:plan|subscription)$', 'label': 'Cancel plan',
             'text': CANCELED_BILLING},
        ])
        payment = MagicMock()
        payment.new_page.return_value = page
        with tempfile.TemporaryDirectory() as directory:
            result = cancel_after_payment(payment, 'order-123456789', Path(directory))
            self.assertEqual(result['status'], 'cancelled')
            self.assertTrue(page.closed)
            log = Path(directory) / 'renewal.jsonl'
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)
            record = json.loads(log.read_text(encoding='utf-8').splitlines()[0])
            self.assertEqual(record['order_id'], 'order-123456789')
            self.assertEqual(record['status'], 'cancelled')

    def test_manual_keeps_billing_tab_open(self):
        page = FakePage(ACTIVE_BILLING)
        payment = MagicMock()
        payment.new_page.return_value = page
        with tempfile.TemporaryDirectory() as directory:
            result = cancel_after_payment(payment, 'order-manual', Path(directory))
            self.assertEqual(result['status'], 'manual')
            self.assertFalse(page.closed)
            self.assertEqual(page.url, BILLING_URL)

    def test_page_open_failure_is_reported_and_logged(self):
        payment = MagicMock()
        payment.new_page.side_effect = RuntimeError('browser closed')
        with tempfile.TemporaryDirectory() as directory:
            result = cancel_after_payment(payment, 'order-closed', Path(directory))
            self.assertEqual(result['status'], 'manual')
            self.assertIn('browser closed', result['detail'])
            log = Path(directory) / 'renewal.jsonl'
            self.assertEqual(len(log.read_text(encoding='utf-8').splitlines()), 1)

    def test_log_failure_does_not_raise(self):
        self.assertFalse(log_renewal('/proc/definitely-missing', 'order-x',
                                     {'status': 'cancelled', 'detail': '', 'url': ''}))

    @patch('scripts.subscription_manager.cancel_renewal',
           return_value={'status': 'cancelled', 'detail': '', 'url': BILLING_URL})
    def test_account_id_is_forwarded_to_api_cancel(self, cancel):
        page = FakePage(ACTIVE_BILLING)
        payment = MagicMock()
        payment.new_page.return_value = page
        cancel_after_payment(payment, 'order-api', None, account_id='acct-7')
        self.assertEqual(cancel.call_args.kwargs.get('account_id'), 'acct-7')


class RenewalGateTests(SimpleTestCase):
    def setUp(self):
        self.payment = MagicMock()
        self.payment.payment_paid_signal = None

    @patch('scripts.fulfillment_browser.cancel_after_payment')
    def test_no_payment_signal_does_nothing(self, cancel):
        state = {}
        self.assertIsNone(maybe_cancel_renewal(self.payment, 'order-1', state))
        cancel.assert_not_called()
        self.assertNotIn('renewal', state)

    @patch('scripts.fulfillment_browser.cancel_after_payment')
    def test_kill_switch_skips_even_with_signal(self, cancel):
        self.payment.payment_paid_signal = 'checkout-confirm'
        with patch.dict('os.environ', {'ASSISTANT_AUTO_CANCEL_RENEWAL': '0'}):
            self.assertIsNone(maybe_cancel_renewal(self.payment, 'order-2', {}))
        cancel.assert_not_called()

    @patch('scripts.fulfillment_browser.cancel_after_payment',
           return_value={'status': 'cancelled', 'detail': '', 'url': ''})
    def test_signal_cancels_only_once_per_order(self, cancel):
        self.payment.payment_paid_signal = 'checkout-confirm'
        self.payment.account_id = 'acct-9'
        state = {}
        with tempfile.TemporaryDirectory() as directory:
            result = maybe_cancel_renewal(self.payment, 'order-3', state, directory)
            self.assertEqual(result['status'], 'cancelled')
            self.assertIsNone(maybe_cancel_renewal(self.payment, 'order-3', state, directory))
        self.assertEqual(cancel.call_count, 1)
        self.assertEqual(cancel.call_args.kwargs.get('account_id'), 'acct-9')

    @patch('scripts.fulfillment_browser.cancel_after_payment', side_effect=RuntimeError('boom'))
    def test_cancel_error_does_not_break_the_order(self, cancel):
        self.payment.payment_paid_signal = 'checkout-confirm'
        result = maybe_cancel_renewal(self.payment, 'order-4', {}, None)
        self.assertEqual(result['status'], 'manual')
        self.assertIn('RuntimeError', result['detail'])

    def test_unreadable_signal_is_ignored(self):
        class Disconnected:
            @property
            def payment_paid_signal(self):
                raise RuntimeError('context closed')

        self.assertIsNone(maybe_cancel_renewal(Disconnected(), 'order-5', {}))


class PaymentSignalTests(SimpleTestCase):
    def watcher(self, context):
        for call in context.on.call_args_list:
            handler = call.args[1] if len(call.args) > 1 else None
            if call.args and call.args[0] == 'response' and getattr(handler, '__name__', '') == '_watch_payment':
                return handler
        self.fail('没有注册付款成功监听。')

    def confirm(self, status=200, payload=None):
        request = SimpleNamespace(
            method='POST', url='https://chatgpt.com/backend-api/payments/checkout/confirm')
        return SimpleNamespace(request=request, status=status, json=lambda: payload)

    def test_completed_confirm_marks_paid(self):
        context = MagicMock()
        payment = PaymentContext(context)
        self.assertIsNone(payment.payment_paid_signal)
        self.watcher(context)(self.confirm(payload={'status': 'complete'}))
        self.assertEqual(payment.payment_paid_signal, 'checkout-confirm')

    def test_paid_payment_status_marks_paid(self):
        context = MagicMock()
        payment = PaymentContext(context)
        self.watcher(context)(self.confirm(payload={'payment_status': 'paid',
                                                    'payment_intent_status': 'succeeded'}))
        self.assertEqual(payment.payment_paid_signal, 'checkout-confirm')

    def test_confirm_needing_action_is_not_a_finished_payment(self):
        context = MagicMock()
        payment = PaymentContext(context)
        self.watcher(context)(self.confirm(
            payload={'status': 'requires_action', 'next_action': {'type': 'redirect_to_url'}}))
        self.assertIsNone(payment.payment_paid_signal)

    def test_confirm_without_completion_status_is_not_enough(self):
        context = MagicMock()
        payment = PaymentContext(context)
        self.watcher(context)(self.confirm(payload={'detail': 'synthetic'}))
        self.assertIsNone(payment.payment_paid_signal)

    def test_confirm_rejection_is_not_a_payment(self):
        context = MagicMock()
        payment = PaymentContext(context)
        self.watcher(context)(self.confirm(status=403, payload={'detail': 'region'}))
        self.assertIsNone(payment.payment_paid_signal)

    def test_other_endpoints_are_ignored(self):
        context = MagicMock()
        payment = PaymentContext(context)
        request = SimpleNamespace(method='POST',
                                  url='https://chatgpt.com/backend-api/payments/checkout')
        self.watcher(context)(SimpleNamespace(
            request=request, status=200, json=lambda: {'status': 'complete'}))
        self.assertIsNone(payment.payment_paid_signal)

    def test_refresh_account_navigation_marks_paid(self):
        context = MagicMock()
        payment = PaymentContext(context)
        payment.guard.blocked.append('https://chatgpt.com/?refresh_account=true')
        self.assertEqual(payment.payment_paid_signal, 'refresh-account')
