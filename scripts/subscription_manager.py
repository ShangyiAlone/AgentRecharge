#!/usr/bin/env python3
"""付款成功后的自动续费取消（仅网页版订阅）。

ChatGPT 网页订阅的取消入口是 Settings → Billing → Cancel plan → Cancel，
取消后当月权益保留到到期日、下月不再扣款。这里用页面文本匹配定位控件，
任何一步不确定就放弃自动点击、保留 Billing 页面交给管理员手动处理，
不会替用户做其他选择。

本模块只操作当前订单自己的账户上下文，不读取或上传任何凭据。
"""
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

BILLING_URL = 'https://chatgpt.com/settings/billing'
CANCEL_ENDPOINT = '/backend-api/subscriptions/cancel'
SUBSCRIPTION_ENDPOINT = '/backend-api/subscriptions'

# 官方 Web 客户端取消订阅的调用（已由真实 HAR 确认）：Cookie 认证 +
# chatgpt-account-id 头 + {"account_id": ...} 请求体；取消后到期不续费。
_CANCEL_JS = """async (accountId) => {
  const r = await fetch('/backend-api/subscriptions/cancel', {
    method: 'POST', credentials: 'include', cache: 'no-store',
    headers: {'Content-Type': 'application/json', 'chatgpt-account-id': accountId},
    body: JSON.stringify({account_id: accountId}),
    signal: AbortSignal.timeout(20000),
  });
  let text = '';
  try { text = await r.text(); } catch (e) {}
  return {http_status: r.status, text: text.slice(0, 500)};
}"""

_SUBSCRIPTION_JS = """async (accountId) => {
  const url = '/backend-api/subscriptions?account_id=' + encodeURIComponent(accountId);
  const r = await fetch(url, {
    credentials: 'include', cache: 'no-store', signal: AbortSignal.timeout(10000),
  });
  if (!r.ok) return {http_status: r.status};
  let data = null;
  try { data = await r.json(); } catch (e) {}
  return {http_status: r.status, data: data};
}"""

# 文本分类：判断进入页面时的订阅状态。
NOT_NEEDED = re.compile(
    r'(no active subscription|(?:do not|don.t) have an active (?:subscription|plan)|'
    r'没有(?:有效|活跃)的?(?:订阅|方案)|暂无(?:有效)?订阅)', re.I)
CANCELLED_MARKERS = re.compile(
    r'(cancels? on|will cancel on|will not renew|won.t renew|no longer renew|'
    r'不会(?:再)?续费|将于.{0,16}(?:取消|到期)|取消成功|已取消订阅|续费已关闭)', re.I)

# 控件文案（正则源码，供页面内 evaluate 使用）。
CANCEL_SOURCES = (r'^cancel$', r'^cancel\s+(?:plan|subscription|renewal)$',
                  r'^取消$', r'^取消(?:方案|订阅|续费)$')
CONFIRM_SOURCES = (r'^cancel\s+(?:plan|subscription)$', r'^取消方案$', r'^取消订阅$',
                   r'^确认取消(?:方案|订阅)?$', r'^确认$', r'^cancel$', r'^取消$',
                   r'^yes,?\s*cancel(?:\s+.*)?$', r'^confirm(?:\s+cancellation)?$')
NEAR_SOURCE = r'cancel\s+plan|cancel\s+subscription|取消方案|取消订阅'

_FIND_JS = """(args) => {
  const [source, flags, nearSource] = args;
  const rx = new RegExp(source, flags);
  const nearRx = nearSource ? new RegExp(nearSource, 'i') : null;
  const visible = (el) => {
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden') return false;
    return el.getClientRects().length > 0;
  };
  const scope = document.querySelector('[role="dialog"]') || document;
  const label = (el) => (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
  const nodes = Array.from(scope.querySelectorAll(
    'button, a, [role="button"], [role="link"], [data-testid]')).filter(visible);
  const matches = nodes.filter((el) => rx.test(label(el)));
  if (!matches.length) return null;
  let chosen = matches.length === 1 ? matches[0] : null;
  if (!chosen && nearRx) {
    const filtered = matches.filter((el) => {
      let node = el;
      for (let i = 0; i < 7 && node; i += 1, node = node.parentElement) {
        if (nearRx.test(node.innerText || '')) return true;
      }
      return false;
    });
    if (filtered.length === 1) chosen = filtered[0];
  }
  if (!chosen) return null;
  document.querySelectorAll('[data-assistant-target]').forEach(
    (el) => el.removeAttribute('data-assistant-target'));
  chosen.setAttribute('data-assistant-target', '1');
  return label(chosen);
}"""


def classify_billing_text(text):
    """把 Billing 页面文本归类，避免对已取消/无订阅的账户重复操作。"""
    if not text:
        return 'unknown'
    if NOT_NEEDED.search(text):
        return 'not_needed'
    if CANCELLED_MARKERS.search(text):
        return 'already'
    return 'unknown'


def _short(error):
    text = str(error).strip().splitlines()[0] if str(error).strip() else error.__class__.__name__
    return text[:160]


def _visible_text(page):
    try:
        return page.inner_text('body', timeout=5000) or ''
    except Exception:
        return ''


def _find_target(page, source, near=None):
    try:
        found = page.evaluate(_FIND_JS, [source, 'i', near])
    except Exception:
        return None
    return found if isinstance(found, str) else None


def _click_target(page, source, near=None):
    label = _find_target(page, source, near)
    if not label:
        return None
    try:
        page.click('[data-assistant-target="1"]', timeout=5000)
    except Exception:
        return None
    return label


def _first_click(page, sources, near=None):
    for source in sources:
        label = _click_target(page, source, near)
        if label:
            return label
    return None


def _subscription_state(page, account_id):
    try:
        response = page.evaluate(_SUBSCRIPTION_JS, account_id)
    except Exception:
        return None
    data = response.get('data') if isinstance(response, dict) else None
    return data if isinstance(data, dict) else None


def _renewal_is_off(state):
    """HAR 实测：取消后 will_renew=false、cancellation_outcome=deactivate。"""
    if not isinstance(state, dict):
        return False
    will_renew = state.get('will_renew')
    if isinstance(will_renew, bool):
        return not will_renew
    outcome = state.get('cancellation_outcome')
    return str(outcome or '').lower() in ('deactivate', 'cancel', 'canceled', 'cancelled')


def _active_until(state):
    if not isinstance(state, dict):
        return ''
    entitlement = state.get('entitlement')
    values = (state.get('active_until'),
              entitlement.get('expires_at') if isinstance(entitlement, dict) else None)
    for value in values:
        if isinstance(value, str) and value:
            return value[:10]
    return ''


def cancel_via_api(page, account_id):
    """调用官方取消接口并复核订阅状态；接口不可用时返回 None 走页面兜底。"""
    if not account_id:
        return None
    try:
        response = page.evaluate(_CANCEL_JS, account_id)
    except Exception:
        return None
    status = response.get('http_status') if isinstance(response, dict) else None
    if not isinstance(status, int) or not 200 <= status < 300:
        return None  # 未登录、接口变更或临时错误：交给页面按钮流程。
    state = _subscription_state(page, account_id)
    if state is None:
        return {'status': 'cancelled',
                'detail': f'官方取消接口 HTTP {status}（未能复核订阅状态）', 'url': page.url}
    if _renewal_is_off(state):
        until = _active_until(state)
        detail = '官方接口确认到期不续费' + (f'（权益保留到 {until}）' if until else '')
        return {'status': 'cancelled', 'detail': detail, 'url': page.url}
    return {'status': 'manual',
            'detail': '取消接口返回成功，但订阅仍显示自动续费，请人工核对', 'url': page.url}


def cancel_renewal(page, *, account_id='', wait_ms=3000):
    """关闭自动续费：优先官方接口，失败时才回退到页面按钮。

    status: cancelled / already / not_needed / manual（需人工处理）
    """
    result = {'status': 'manual', 'detail': '未执行', 'url': BILLING_URL}
    try:
        page.goto(BILLING_URL, wait_until='domcontentloaded', timeout=30000)
    except Exception as error:
        result['detail'] = f'打开 Billing 页面失败：{_short(error)}'
        return result
    api_result = cancel_via_api(page, account_id)
    if api_result is not None:
        return api_result
    page.wait_for_timeout(wait_ms)
    result['url'] = page.url
    text = _visible_text(page)
    state = classify_billing_text(text)
    if state == 'not_needed':
        return {'status': 'not_needed', 'detail': '该账户没有有效订阅', 'url': page.url}
    if state == 'already':
        return {'status': 'already', 'detail': '订阅已处于不续费状态', 'url': page.url}

    before = set(page.context.pages)
    clicked = _first_click(page, CANCEL_SOURCES, NEAR_SOURCE)
    if not clicked:
        # ChatGPT 设置页是客户端渲染，首次读取可能尚未出现控件；再等一轮后重试。
        page.wait_for_timeout(wait_ms * 2)
        text = _visible_text(page)
        state = classify_billing_text(text)
        if state == 'not_needed':
            return {'status': 'not_needed', 'detail': '该账户没有有效订阅', 'url': page.url}
        if state == 'already':
            return {'status': 'already', 'detail': '订阅已处于不续费状态', 'url': page.url}
        clicked = _first_click(page, CANCEL_SOURCES, NEAR_SOURCE)
    if not clicked:
        return {'status': 'manual', 'detail': 'Billing 页面未找到「Cancel plan → Cancel」控件',
                'url': page.url}
    page.wait_for_timeout(wait_ms)

    target = page
    opened = [item for item in page.context.pages if item not in before]
    if opened:
        target = opened[-1]
        try:
            target.wait_for_load_state('domcontentloaded', timeout=15000)
        except Exception:
            pass
        target.wait_for_timeout(wait_ms)

    if CANCELLED_MARKERS.search(_visible_text(target)):
        return {'status': 'cancelled', 'detail': f'已关闭续费（{clicked}）', 'url': target.url}

    confirmed = _first_click(target, CONFIRM_SOURCES)
    if confirmed:
        target.wait_for_timeout(wait_ms)
    text = _visible_text(target)
    if classify_billing_text(text) == 'already' or CANCELLED_MARKERS.search(text):
        step = f'{clicked} → {confirmed}' if confirmed else clicked
        return {'status': 'cancelled', 'detail': f'已关闭续费（{step}）', 'url': target.url}
    return {'status': 'manual',
            'detail': f'已点击「{clicked}」，但未检测到取消确认文案，请人工核对',
            'url': target.url}


def cancel_after_payment(payment, order_id='', directory=None, *, account_id=''):
    """在本单账户上下文里打开独立标签页取消续费，返回结果并写本地日志。

    优先调用官方取消接口（account_id 来自已核对的订单身份），接口不可用或
    未提供 account_id 时才回退到页面按钮。独立标签页不会打断付款成功页；
    仅当需要人工确认时才保留该标签页。
    """
    page = None
    try:
        page = payment.new_page()
        result = cancel_renewal(page, account_id=account_id)
    except Exception as error:
        result = {'status': 'manual', 'detail': f'自动取消续费失败：{_short(error)}', 'url': ''}
    if page is not None:
        keep = result.get('status') == 'manual' and bool(result.get('url'))
        if not keep:
            try:
                page.close()
            except Exception:
                pass
    if directory is not None:
        log_renewal(directory, order_id, result)
    return result


def log_renewal(directory, order_id, result):
    """把每个订单的续费取消结果追加到本地日志。"""
    try:
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        line = json.dumps({
            'ts': datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z'),
            'order_id': order_id,
            'status': result.get('status'),
            'detail': result.get('detail'),
            'url': result.get('url'),
        }, ensure_ascii=False) + '\n'
        handle = os.open(directory / 'renewal.jsonl',
                         os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
        try:
            os.write(handle, line.encode('utf-8'))
        finally:
            os.close(handle)
        return True
    except Exception:
        return False
