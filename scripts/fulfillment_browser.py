#!/usr/bin/env python3
"""Operator browser companion with temporary and local payment profiles.

For each order the companion verifies the customer's identity, then calls the
official ChatGPT checkout API under the customer's identity to create a Stripe
payment session, and opens the hosted payment page for a manual card payment.
It never executes a payment itself.
"""
import argparse
import base64
import fcntl
import http.client
import http.cookiejar
import json
import os
import re
import shutil
import socket
import socketserver
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

try:  # 兼容 `python scripts/fulfillment_browser.py` 与 `python -m scripts.fulfillment_browser`
    from network_recorder import NavigationGuard, NetworkRecorder, export_har
    from subscription_manager import cancel_after_payment
except ImportError:  # pragma: no cover - 以包方式导入时走这里
    from scripts.network_recorder import NavigationGuard, NetworkRecorder, export_har
    from scripts.subscription_manager import cancel_after_payment


PAYMENT_PROFILE = Path(__file__).resolve().parents[1] / '.payment-browser'
NETWORK_LOG_DIR = PAYMENT_PROFILE / 'logs'
PAYMENT_CONFIRM_PATH = '/backend-api/payments/checkout/confirm'
# 官方支付页的「将付款信息保存至 OpenAI OpCo, LLC，以便日后购买时使用」复选框，
# 最终只影响 confirm 请求里的 save_payment_method_for_reuse 字段；这里一律强制 false。
PAYMENT_SAVE_FIELD = 'save_payment_method_for_reuse'
PAYMENT_REFRESH_MARKER = 'refresh_account=true'
PAYMENT_PENDING_MARKERS = ('next_action', 'requires_action', 'requires_confirmation',
                           'requires_payment_method')
PAYMENT_DONE_STATES = {'succeeded', 'paid', 'complete', 'completed', 'success'}
GOOGLE_DOMAINS = ('google.com', 'google.com.hk', 'google.cn')
CHATGPT_SESSION_COOKIE = '__Secure-next-auth.session-token'
# NextAuth.js v4 reserves 163 bytes for the cookie name and attributes.
SESSION_COOKIE_CHUNK_SIZE = 4096 - 163
CHATGPT_LOGIN_PROMPT = re.compile(
    r'^(?:Your session has expired|Please log in again to continue using the app|'
    r'(?:(?:您|你)的)?(?:登录)?会话已过期)[.!。]?$', re.IGNORECASE,
)
ORDER_ORIGINS = {'https://chatgpt.com', 'https://chat.openai.com',
                 'https://auth.openai.com', 'https://auth0.openai.com',
                 'https://checkout.stripe.com', 'https://billing.stripe.com',
                 'https://pay.openai.com', 'https://api.stripe.com',
                 'https://js.stripe.com', 'https://hooks.stripe.com'}
# 官方升级接口：以客户身份（Bearer accessToken）创建 Stripe 支付单。
# 请求体保持官方网页原生的最小字段集；entry_point / promo_campaign / locale /
# success_url 等额外字段会污染默认行为导致支付链接异常，不要添加。
CHECKOUT_ENDPOINT = 'https://chatgpt.com/backend-api/payments/checkout'
CHECKOUT_CANCEL_URL = 'https://chatgpt.com/#pricing'
# Stripe payment_pages init：拿带权威 #fid 片段的 hosted 长链（响应缺片段时的可靠路径）。
STRIPE_INIT_BASE = 'https://api.stripe.com/v1/payment_pages/'
STRIPE_API_VERSION = '2025-03-31.basil; checkout_server_update_beta=v1; checkout_manual_approval_preview=v1'
# OpenAI 网页内置的公开 Stripe publishable key，仅在 checkout 响应未携带时兜底。
STRIPE_PUBLISHABLE_KEY_FALLBACK = ('pk_live_51HOrSwC6h1nxGoI3lTAgRjYVrz4dU3fVOabyCcKR3pbEJguCVAlq'
                                   'CxdxCUvoRh1XWwRacViovU3kLKvpkjh7IqkW00iXQsjo3n')
# 官方网页前端建单的原生特征（真实 HAR 实测）：Cookie 认证（从不带 Bearer）、请求必须携带
# 官方 sentinel SDK 生成的反爬令牌（flow=chatgpt_checkout，含 proofofwork，手工请求无法伪造）、
# custom 内嵌模式（支付表单直接渲染在 chatgpt.com 页内）、账单国取出口 IP 所在国。
# 因此首选让官方界面自行建单；接口建单仅作回退，并尽量逐字段对齐官方请求。
CHECKOUT_SOURCE = 'chatgpt_web_merged'
CHECKOUT_ENTRY_POINT = 'all_plans_pricing_modal'
PRICING_MODAL_URL = 'https://chatgpt.com/#pricing'
CHECKOUT_WRAPPER_BASE = 'https://chatgpt.com/checkout/'
# 官方客户端按出口 IP 所在国选择账单国/币种；这里用 Cloudflare trace 读取所在国并映射常见币种，
# 避免硬编码 US/USD 与实际出口 IP 脱节（正是典型的风控不一致信号）。
IP_COUNTRY_CURRENCY = {
    'AU': 'AUD', 'BR': 'BRL', 'CA': 'CAD', 'CH': 'CHF', 'DE': 'EUR', 'ES': 'EUR',
    'FR': 'EUR', 'GB': 'GBP', 'HK': 'HKD', 'ID': 'IDR', 'IN': 'INR', 'IT': 'EUR',
    'JP': 'JPY', 'KR': 'KRW', 'MX': 'MXN', 'MY': 'MYR', 'NL': 'EUR', 'NZ': 'NZD',
    'PH': 'PHP', 'SG': 'SGD', 'TH': 'THB', 'TR': 'TRY', 'TW': 'TWD', 'US': 'USD',
    'VN': 'VND',
}
# 官方定价弹窗里 Plus 方案的升级按钮文案（覆盖中英；其余语言走接口回退）。
UPGRADE_BUTTON_PATTERNS = (
    r'^\s*get\s+plus\s*$', r'^\s*upgrade(?:\s+to\s+plus|\s+plan)?\s*$',
    r'^\s*升级(?:到|至)?\s*plus\s*$', r'^\s*立即升级\s*$', r'^\s*升级方案\s*$',
    r'^\s*获取\s*plus\s*$',
)


def google_host(host):
    host = host.lower().lstrip('.')
    return any(host == domain or host.endswith('.' + domain) for domain in GOOGLE_DOMAINS)


def prepare_payment_profile(profile):
    # Do not restore an old customer tab if Chrome was previously interrupted.
    preferences = profile / 'Default' / 'Preferences'
    preferences.parent.mkdir(mode=0o700, exist_ok=True)
    data = json.loads(preferences.read_text()) if preferences.exists() else {}
    data.setdefault('session', {}).update({'restore_on_startup': 5, 'startup_urls': []})
    preferences.write_text(json.dumps(data))
    preferences.chmod(0o600)


@contextmanager
def payment_profile_lock(profile=PAYMENT_PROFILE):
    """Use only our dedicated local directory, with one helper at a time."""
    profile = Path(profile)
    if profile.is_symlink():
        raise ValueError('付款浏览器目录不能是符号链接。')
    profile.mkdir(mode=0o700, parents=True, exist_ok=True)
    profile.chmod(0o700)
    fd = os.open(profile / '.helper.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('付款浏览器正在使用中，请先关闭另一个助手或配置窗口。') from None
        yield profile
    finally:
        os.close(fd)


def chrome_executable():
    mac = Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    if mac.is_file():
        return str(mac)
    for name in ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser'):
        executable = shutil.which(name)
        if executable:
            return executable
    raise ValueError('找不到本机 Chrome，请先安装 Google Chrome。')


class _ProxyBridgeServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def start_auth_proxy_bridge(host, port, username, password):
    """Give Chrome a local no-auth proxy that forwards to an authenticated upstream.

    Chrome cannot take proxy credentials on the command line without opening a
    native auth dialog, so the payment browser talks to 127.0.0.1 and the bridge
    adds Proxy-Authorization for the real proxy.
    """
    auth = base64.b64encode(f'{username}:{password}'.encode()).decode()
    upstream = (host, port)

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            try:
                request_line = self.rfile.readline(65536)
                if not request_line:
                    return
                parts = request_line.decode('latin-1').split()
                if len(parts) < 2:
                    return
                method, target = parts[0], parts[1]
                headers = []
                while True:
                    header = self.rfile.readline(65536)
                    if header in (b'\r\n', b'\n', b''):
                        break
                    lowered = header.lower()
                    if lowered.startswith(b'proxy-authorization:'):
                        continue
                    if lowered.startswith(b'proxy-connection:'):
                        header = b'Connection:' + header.split(b':', 1)[1]
                    headers.append(header)
                connection = socket.create_connection(upstream, timeout=20)
                if method.upper() == 'CONNECT':
                    connection.sendall(
                        f'CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n'
                        f'Proxy-Authorization: Basic {auth}\r\n\r\n'.encode('latin-1'))
                    head = b''
                    while b'\r\n\r\n' not in head and len(head) < 65536:
                        chunk = connection.recv(4096)
                        if not chunk:
                            break
                        head += chunk
                    if b' 200' not in head.split(b'\r\n', 1)[0]:
                        self.wfile.write(b'HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n')
                        connection.close()
                        return
                    self.wfile.write(b'HTTP/1.1 200 Connection Established\r\n\r\n')
                    self.wfile.flush()
                else:
                    connection.sendall(request_line)
                    for header in headers:
                        connection.sendall(header)
                    connection.sendall(f'Proxy-Authorization: Basic {auth}\r\n'.encode('latin-1'))
                    connection.sendall(b'\r\n')
                self._relay(connection)
            except OSError:
                return

        def _relay(self, connection):
            def pipe(source, destination):
                try:
                    while True:
                        data = source.recv(65536)
                        if not data:
                            break
                        destination.sendall(data)
                except OSError:
                    pass
                finally:
                    try:
                        destination.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
            worker = threading.Thread(target=pipe, args=(self.connection, connection), daemon=True)
            worker.start()
            pipe(connection, self.connection)
            worker.join(timeout=5)
            connection.close()

    server = _ProxyBridgeServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def playwright_proxy(proxy):
    """Temporary Playwright windows can take authenticated proxies directly."""
    if not proxy:
        return None
    protocol = proxy.get('protocol') or 'http'
    result = {'server': f'{protocol}://{proxy["host"]}:{proxy["port"]}'}
    if proxy.get('username'):
        result['username'] = proxy['username']
        result['password'] = proxy.get('password') or ''
    return result


class NativeChrome:
    """Own a normal Chrome process in our private profile, never the daily profile."""
    def __init__(self, profile):
        self.profile = profile
        self.process = None
        self.bridge = None

    def start(self, debugging=False, proxy=None):
        prepare_payment_profile(self.profile)
        args = [chrome_executable(), f'--user-data-dir={self.profile}',
                '--no-first-run', '--no-default-browser-check', '--new-window']
        if proxy:
            protocol = proxy.get('protocol') or 'http'
            host, port = proxy['host'], int(proxy['port'])
            username, password = proxy.get('username') or '', proxy.get('password') or ''
            if protocol in ('http', 'https'):
                if username:
                    self.bridge = start_auth_proxy_bridge(host, port, username, password)
                    args.append(f'--proxy-server=http://127.0.0.1:{self.bridge.server_address[1]}')
                else:
                    args.append(f'--proxy-server={protocol}://{host}:{port}')
            elif protocol == 'socks5':
                if username:
                    raise ValueError('常驻付款浏览器不支持带账号密码的 SOCKS5 代理，请改用 HTTP 代理。')
                args.append(f'--proxy-server=socks5://{host}:{port}')
            else:
                raise ValueError('代理协议无效。')
        if debugging:
            (self.profile / 'DevToolsActivePort').unlink(missing_ok=True)
            args += ['--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0']
        args.append('about:blank' if debugging else 'chrome://settings/payments')
        # No credentials on the command line, browser output or shared debug port.
        self.process = subprocess.Popen(args, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def endpoint(self):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise ValueError('Chrome 已退出，请先关闭旧的付款窗口再重试。')
            try:
                lines = (self.profile / 'DevToolsActivePort').read_text().splitlines()
                if (len(lines) >= 2 and lines[0].isdigit() and 0 < int(lines[0]) < 65536
                        and re.fullmatch(r'/devtools/browser/[A-Za-z0-9-]+', lines[1])):
                    return f'ws://127.0.0.1:{lines[0]}{lines[1]}'
            except FileNotFoundError:
                pass
            time.sleep(0.1)
        raise ValueError('连接付款浏览器超时，请关闭旧窗口后重试。')

    def close(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        if self.bridge is not None:
            self.bridge.shutdown()
            self.bridge.server_close()
            self.bridge = None


def without_saved_payment(post_data):
    """Confirm body with card saving forced off; other bodies pass through unchanged."""
    if not post_data:
        return post_data
    try:
        payload = json.loads(post_data)
    except (TypeError, ValueError):
        return post_data
    if not isinstance(payload, dict):
        return post_data
    payload[PAYMENT_SAVE_FIELD] = False
    return json.dumps(payload, ensure_ascii=False, separators=(',', ':'))


def forbid_saving_payment(context):
    """Force every checkout confirm to skip storing the card for future purchases.

    The save checkbox is rendered by Stripe inside an iframe, so unchecking it in
    the DOM is not reliable. Rewriting the confirm payload is authoritative: the
    card is never attached to the account even if the box is left checked.
    """
    def handler(route):
        try:
            body = without_saved_payment(route.request.post_data)
            if body is not None and body != route.request.post_data:
                route.continue_(post_data=body)
            else:
                route.continue_()
        except Exception:
            try:
                route.continue_()
            except Exception:
                pass
    try:
        context.route('**' + PAYMENT_CONFIRM_PATH, handler)
    except Exception:
        return None
    return handler


class PaymentContext:
    """Keep Google/payment preferences while cleaning order website sessions."""
    def __init__(self, context, shutdown=None):
        self.context = context
        self.shutdown = shutdown
        self.closed = False
        self.recorder = None
        self.guard = NavigationGuard(context)
        self.save_guard = forbid_saving_payment(context)
        self.payment_confirmed = False
        self.account_id = ''
        self.origins = set(ORDER_ORIGINS)
        context.on('close', self._on_close)
        context.on('request', self._record_origin)
        context.on('response', self._watch_payment)

    def _watch_payment(self, response):
        """只认本单 confirm 已完成的响应；需要二次验证时等 refresh 跳转再确认。"""
        try:
            request = response.request
            if request.method != 'POST' or PAYMENT_CONFIRM_PATH not in request.url:
                return
            if not 200 <= int(response.status) < 300:
                return
            try:
                data = response.json()
            except Exception:
                return  # 无响应体或不是 JSON：不据此判定付款完成。
            if not isinstance(data, dict):
                return
            if any(data.get(key) for key in PAYMENT_PENDING_MARKERS):
                return
            for key in ('status', 'payment_status', 'payment_intent_status'):
                if str(data.get(key) or '').lower() in PAYMENT_DONE_STATES:
                    self.payment_confirmed = True
                    return
        except Exception:
            pass

    @property
    def payment_paid_signal(self):
        """返回付款完成信号来源；没有信号时返回 None。"""
        if self.payment_confirmed:
            return 'checkout-confirm'
        if self.guard is not None and any(PAYMENT_REFRESH_MARKER in url for url in self.guard.blocked):
            return 'refresh-account'
        for page in self.pages:
            try:
                if PAYMENT_REFRESH_MARKER in page.url:
                    return 'refresh-account'
            except Exception:
                pass
        return None

    def start_recording(self, order_id=''):
        """按订单实时记录请求/响应；任何记录故障都不影响订单。"""
        self.stop_recording()
        if os.environ.get('ASSISTANT_NETWORK_LOG', '1') == '0':
            return None
        directory = os.environ.get('ASSISTANT_NETWORK_LOG_DIR') or NETWORK_LOG_DIR
        try:
            self.recorder = NetworkRecorder(directory, order_id).start(self.context)
        except Exception:
            self.recorder = None
        return self.recorder

    def stop_recording(self):
        recorder, self.recorder = self.recorder, None
        if recorder is not None:
            try:
                recorder.stop()
            except Exception:
                pass

    @property
    def network_log(self):
        return self.recorder.path if self.recorder else None

    def _on_close(self, *_):
        self.closed = True

    def _record_origin(self, request):
        parsed = urlsplit(request.url)
        if parsed.scheme in ('https', 'http') and parsed.hostname and not google_host(parsed.hostname):
            self.origins.add(f'{parsed.scheme}://{parsed.netloc}')

    @property
    def pages(self):
        return self.context.pages

    def add_cookies(self, cookies):
        self.context.add_cookies(cookies)

    def new_page(self):
        return self.context.new_page()

    def clear_order_data(self):
        self.stop_recording()
        # Keep a blank page alive while closing all old order/payment tabs.
        blank = self.context.new_page()
        for page in self.context.pages:
            if page != blank:
                page.close()
        cookies = self.context.cookies()
        origins = set(self.origins)
        for cookie in cookies:
            host = cookie['domain'].lstrip('.')
            if not google_host(host):
                origins.update((f'https://{host}', f'http://{host}'))
        session = self.context.new_cdp_session(blank)
        try:
            session.send('Network.clearBrowserCache')
            for origin in sorted(origins):
                session.send('Storage.clearDataForOrigin', {'origin': origin, 'storageTypes': 'all'})
            # Explicit deletion also covers cookie paths and partitions.
            for cookie in cookies:
                if not google_host(cookie['domain']):
                    self.context.clear_cookies(name=cookie['name'], domain=cookie['domain'], path=cookie['path'])
        finally:
            session.detach()
        self.origins = set(ORDER_ORIGINS)

    def close(self):
        if self.closed:
            return  # The next launch cleans again if the user closed Chrome first.
        self.stop_recording()
        if self.guard is not None:
            try:
                self.guard.close()
            except Exception:
                pass
            self.guard = None
        try:
            self.clear_order_data()
        finally:
            try:
                if self.shutdown:
                    self.shutdown()
                else:
                    self.context.close()
            finally:
                self.closed = True


class PaymentBrowser:
    """One local Chrome kept open across orders; order data is cleaned between
    orders and never shared by concurrent orders."""
    _payment_browser = True

    def __init__(self, chromium, profile):
        self.chromium, self.profile = chromium, profile
        self.active = None
        self.session = None
        self.failed = False
        self.native = None
        self.connection = None
        self.proxy_signature = None

    def _shutdown(self):
        try:
            if self.connection:
                self.connection.close()
        finally:
            if self.native:
                self.native.close()

    def _reusable(self):
        """The Chrome launched for the previous order is still running and reachable."""
        if self.session is None or self.session.closed:
            return False
        if self.native is None or self.native.process is None or self.native.process.poll() is not None:
            return False
        try:
            self.session.pages  # Accessing a dead CDP connection raises.
        except Exception:
            return False
        return True

    def new_context(self, proxy=None, **_):
        if self.failed:
            raise ValueError('付款浏览器清理失败，请退出助手后重试。')
        signature = json.dumps({key: (proxy or {}).get(key) for key in
                                ('id', 'protocol', 'host', 'port', 'username')}, sort_keys=True)
        if self.active is not None and self.proxy_signature != signature:
            # Proxy is fixed when Chrome starts, so switching orders must restart it.
            self.active.close()
            self.active = None
            self._shutdown()
            self.session = None
            self.native = None
            self.connection = None
        if self.active is not None:
            if self.active.closed:
                self.active = None  # The user closed the window; relaunch below.
            else:
                raise ValueError('付款浏览器一次只能处理一个订单。')
        if self._reusable() and self.proxy_signature == signature:
            self.active = self.session
            self.active.clear_order_data()
            return self.active
        self.native = NativeChrome(self.profile)
        try:
            if proxy:
                self.native.start(debugging=True, proxy=proxy)
            else:
                self.native.start(debugging=True)
            self.connection = self.chromium.connect_over_cdp(self.native.endpoint(), timeout=20000)
            context = self.connection.contexts[0]
            self.active = self.session = PaymentContext(context, shutdown=self._shutdown)
            self.proxy_signature = signature
            self.active.clear_order_data()
        except Exception:
            self.failed = True
            self._shutdown()
            raise
        return self.active

    def release(self, context):
        """订单结束：清理本单网站数据，但保持付款浏览器打开，下一单直接复用。"""
        if self.active is not context:
            return
        self.active = None
        stop = getattr(context, 'stop_recording', None)
        if callable(stop):
            stop()
        try:
            context.clear_order_data()
        except Exception:
            pass  # 浏览器已退出时 closed 标记会阻止复用；否则下一单开始时会重新清理。

    def close(self):
        try:
            if self.active:
                self.active.close()
        finally:
            self._shutdown()


def setup_payment_browser(profile):
    # Manual configuration has no Playwright or debugging connection.
    browser = NativeChrome(profile)
    try:
        browser.start()
        print('已打开付款专用 Chrome。点击右上角头像手动登录 Google，再设置「付款方式」自动填充。')
        print('无需在代码或配置文件填写账号、密码或银行卡。配置完成后关闭整个窗口即可。')
        print('如启用 Google 同步，请仅启用需要的付款资料，不同步订单浏览历史和标签页。')
        print('浏览器资料仅保存在本机 .payment-browser/；Google 登录和自动填卡是否可用以实际页面为准。')
        print('这是普通独立 Chrome 配置窗口；配置阶段不连接自动化助手。关闭整个窗口或 Ctrl+C 结束。')
        browser.process.wait()
    finally:
        browser.close()


class ApiError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Api:
    def __init__(self, server):
        parsed = urlsplit(server)
        if (parsed.scheme not in ('https', 'http') or not parsed.netloc or parsed.username or parsed.password
                or parsed.path not in ('', '/') or parsed.query or parsed.fragment):
            raise ValueError('Server must be an origin without path, credentials or query.')
        if parsed.scheme != 'https' and parsed.hostname not in ('localhost', '127.0.0.1', '::1'):
            raise ValueError('Remote servers require HTTPS.')
        self.server = server.rstrip('/')
        self.opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.csrf = ''
        self.agent_token = ''

    def request(self, path, data=None):
        headers = {'Origin': self.server, 'Accept': 'application/json',
                   # Cloudflare 对 Python 默认签名（Python-urllib）返回 1010 封禁；
                   # 助手是一方管理工具，使用专属 UA 标识以通过浏览器签名检查。
                   'User-Agent': 'AgentRecharge-FulfillmentBrowser/1.0'}
        if self.agent_token:
            headers['X-Agent-Token'] = self.agent_token
        if data is not None:
            headers.update({'Content-Type': 'application/json', 'X-CSRFToken': self.csrf})
        request = urllib.request.Request(self.server+'/api/'+path,
            data=json.dumps(data).encode() if data is not None else None, headers=headers)
        try:
            with self.opener.open(request, timeout=20) as response:
                result = json.loads(response.read(262144))
        except urllib.error.HTTPError as exc:
            try:
                message = json.loads(exc.read(16384)).get('error', '请求被拒绝')
            except (ValueError, AttributeError):
                message = '请求被拒绝'
            raise ApiError(exc.code, message) from None
        self.csrf = result.get('csrf', self.csrf)
        return result


def verified_identity(actual, expected):
    return (isinstance(actual, dict) and (actual.get('email') or '').casefold() == expected['email'].casefold()
            and actual.get('account_id') == expected['account_id'])


class OrderOpenError(ValueError):
    """Safe diagnostic with no customer or browser data."""


class CheckoutError(ValueError):
    """Official checkout creation failed; message is safe to display."""


def browser_error_detail(error):
    # Browser exceptions may contain URLs or credentials. Emit only known categories.
    message = str(error).lower()
    for markers, detail in (
        (('target page, context or browser has been closed', 'target closed',
          'session closed', 'browser has been closed'), '浏览器窗口或控制连接已关闭'),
        (('invalid cookie fields', 'sanitizing cookie', 'unable to set cookie'),
         '浏览器拒绝写入 Cookie'),
        (('timeout', 'timed out'), '浏览器操作超时'),
    ):
        if any(marker in message for marker in markers):
            return detail
    return type(error).__name__


def chatgpt_session_cookies(token, expires):
    # The server validates session tokens as ASCII, so character and byte counts match.
    cookie = {'name': CHATGPT_SESSION_COOKIE, 'value': token,
              'domain': '.chatgpt.com', 'path': '/', 'secure': True, 'httpOnly': True,
              'sameSite': 'Lax', 'expires': expires}
    if len(token) <= SESSION_COOKIE_CHUNK_SIZE:
        return [cookie]
    return [
        {**cookie, 'name': f'{CHATGPT_SESSION_COOKIE}.{index}',
         'value': token[start:start + SESSION_COOKIE_CHUNK_SIZE]}
        for index, start in enumerate(range(0, len(token), SESSION_COOKIE_CHUNK_SIZE))
    ]


def verify_chatgpt_session(page, job):
    actual = page.evaluate("""async () => {
      const r = await fetch('https://chatgpt.com/api/auth/session', {
        credentials: 'include', cache: 'no-store', signal: AbortSignal.timeout(10000),
      });
      if (!r.ok) return {http_status:r.status};
      const d = await r.json();
      return {email:d.user?.email,account_id:d.account?.id};
    }""")
    status = actual.get('http_status') if isinstance(actual, dict) else None
    if type(status) is int and 400 <= status <= 599:
        raise OrderOpenError(f'ChatGPT 会话接口返回 HTTP {status}，未能核对账户。')
    if not isinstance(actual, dict) or not actual.get('email') or not actual.get('account_id'):
        raise OrderOpenError('ChatGPT 未返回完整的登录账户信息，请让账号本人检查登录状态。')
    if not verified_identity(actual, job):
        raise OrderOpenError('ChatGPT 返回的账户与订单不符。')


def access_token_claims(token):
    """Decode the unsigned payload of a ChatGPT accessToken JWT (structure check only)."""
    parts = token.split('.') if isinstance(token, str) else []
    if len(parts) != 3:
        return {}
    try:
        padded = parts[1] + '=' * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded.encode()))
    except (ValueError, TypeError):
        return {}
    return claims if isinstance(claims, dict) else {}


def verify_access_token(page, job):
    """Token-only orders: confirm via official APIs that the accessToken matches the order identity."""
    token = job.get('accessToken') or ''
    claims = access_token_claims(token)
    if not claims:
        raise OrderOpenError('订单的 accessToken 无法解析（可能是旧订单），无法创建官方支付单。')
    exp = claims.get('exp')
    if isinstance(exp, (int, float)) and exp <= time.time():
        raise OrderOpenError('accessToken 已过期，请让账号本人重新提交 Session。')
    auth = claims.get('https://api.openai.com/auth')
    profile = claims.get('https://api.openai.com/profile')
    if isinstance(auth, dict) and auth.get('chatgpt_account_id') and auth['chatgpt_account_id'] != job['account_id']:
        raise OrderOpenError('accessToken 的账户 ID 与订单不符。')
    if (isinstance(profile, dict) and isinstance(profile.get('email'), str) and profile['email']
            and profile['email'].casefold() != job['email'].casefold()):
        raise OrderOpenError('accessToken 的邮箱与订单不符。')
    live = page.evaluate("""async (args) => {
      const r = await fetch('https://chatgpt.com/backend-api/accounts/check/v4-2023-04-27', {
        credentials: 'include', cache: 'no-store',
        headers: {'Authorization': 'Bearer ' + args.accessToken},
        signal: AbortSignal.timeout(12000),
      });
      if (!r.ok) return {http_status:r.status};
      const d = await r.json();
      return {accounts:Object.keys((d && d.accounts) || {})};
    }""", {'accessToken': token})
    status = live.get('http_status') if isinstance(live, dict) else None
    if type(status) is int and 400 <= status <= 599:
        raise OrderOpenError(f'ChatGPT 账户接口返回 HTTP {status}，accessToken 可能已失效。')
    accounts = live.get('accounts') if isinstance(live, dict) else None
    if not isinstance(accounts, list) or job['account_id'] not in accounts:
        raise OrderOpenError('官方账户列表中没有该订单的账户，请让账号本人重新提交 Session。')


def checkout_settings(page=None):
    """Billing identity: explicit env overrides win, else mirror the official
    client by deriving the country from the exit IP (Cloudflare trace)."""
    country = (os.environ.get('CHATGPT_BILLING_COUNTRY') or '').strip().upper()
    currency = (os.environ.get('CHATGPT_BILLING_CURRENCY') or '').strip().upper()
    if (not country or not currency) and page is not None:
        geo = page.evaluate("""async () => {
          try {
            const r = await fetch('https://chatgpt.com/cdn-cgi/trace',
                                  {cache: 'no-store', signal: AbortSignal.timeout(8000)});
            if (!r.ok) return {};
            const m = (await r.text()).match(/^loc=(\\w\\w)\\s*$/m);
            return m ? {country: m[1]} : {};
          } catch (e) { return {}; }
        }""")
        geo_country = geo.get('country') if isinstance(geo, dict) else ''
        if not country and isinstance(geo_country, str) and len(geo_country) == 2:
            country = geo_country.upper()
        if not currency and country:
            currency = IP_COUNTRY_CURRENCY.get(country, '')
    plan = (os.environ.get('CHATGPT_CHECKOUT_PLAN') or 'chatgptplusplan').strip() or 'chatgptplusplan'
    return {'plan_name': plan, 'country': country or 'US', 'currency': currency or 'USD'}


def hosted_checkout_body(settings):
    # 社区实测可用的 hosted 最小字段集；entry_point 等额外字段会污染 hosted 支付链接，不要添加。
    return {'plan_name': settings['plan_name'], 'checkout_ui_mode': 'hosted',
            'billing_details': {'country': settings['country'], 'currency': settings['currency']},
            'cancel_url': CHECKOUT_CANCEL_URL}


def official_checkout_body(settings):
    """Mirror the native web request field-for-field (custom embedded checkout)."""
    return {'plan_name': settings['plan_name'], 'checkout_source': CHECKOUT_SOURCE,
            'entry_point': CHECKOUT_ENTRY_POINT,
            'billing_details': {'country': settings['country'], 'currency': settings['currency']},
            'supports_saved_payment_link': True, 'checkout_ui_mode': 'custom',
            'cancel_url': PRICING_MODAL_URL, 'purchase_attempt_id': str(uuid.uuid4())}


def chatgpt_checkout(page, job, body, *, bearer=False):
    """Create the checkout session under the customer's identity (in-page fetch).

    The official web client authenticates with session cookies alone and never
    sends a Bearer header; only token-only orders (no cookie) must use Bearer.
    """
    headers = {'Content-Type': 'application/json', 'chatgpt-account-id': job.get('account_id') or '',
               'oai-language': 'en-US', 'x-openai-checkout-source': CHECKOUT_SOURCE}
    if bearer:
        headers['Authorization'] = 'Bearer ' + (job.get('accessToken') or '')
    result = page.evaluate("""async (args) => {
      const r = await fetch('https://chatgpt.com/backend-api/payments/checkout', {
        method: 'POST', credentials: 'include', cache: 'no-store',
        headers: args.headers,
        body: JSON.stringify(args.body), signal: AbortSignal.timeout(20000),
      });
      const text = await r.text();
      let data = null; try { data = JSON.parse(text); } catch (e) {}
      return {http_status:r.status, data:data, text:text.slice(0, 300)};
    }""", {'headers': headers, 'body': body})
    status = result.get('http_status') if isinstance(result, dict) else None
    if type(status) is not int or status != 200:
        data = result.get('data') if isinstance(result, dict) else None
        detail = ''
        if isinstance(data, dict):
            for key in ('detail', 'message', 'error'):
                value = data.get(key)
                if isinstance(value, str) and value:
                    detail = value[:200]
                    break
        raise CheckoutError(f'官方 checkout 接口返回 HTTP {status}' + (f'：{detail}' if detail else ''))
    data = result.get('data')
    if not isinstance(data, dict):
        raise CheckoutError('官方 checkout 接口返回了无法解析的内容。')
    return data


def checkout_session_id(data):
    sid = data.get('checkout_session_id')
    if isinstance(sid, str) and sid.strip():
        return sid.strip()
    for key in ('url', 'checkout_url', 'openai_checkout_url'):
        value = data.get(key)
        if isinstance(value, str):
            match = re.search(r'cs_(?:live|test)_[A-Za-z0-9]+', value)
            if match:
                return match.group(0)
    return ''


def client_secret_fragment(data, sid):
    secret = data.get('client_secret')
    marker = sid + '_secret_'
    if isinstance(secret, str) and sid and marker in secret:
        fragment = secret.split(marker, 1)[1]
        if fragment:
            return '#' + fragment
    return ''


def stripe_init_hosted_url(context, sid, publishable_key):
    """Ask Stripe for the authoritative hosted URL. Sent without an Origin header,
    mirroring the official checkout page; any failure simply yields ''."""
    form = {
        'browser_locale': 'en-US',
        'browser_timezone': 'Asia/Shanghai',
        'elements_session_client[client_betas][0]': 'custom_checkout_server_updates_1',
        'elements_session_client[client_betas][1]': 'custom_checkout_manual_approval_1',
        'elements_session_client[elements_init_source]': 'custom_checkout',
        'elements_session_client[referrer_host]': 'chatgpt.com',
        'elements_session_client[stripe_js_id]': os.urandom(16).hex(),
        'elements_session_client[locale]': 'en',
        'elements_session_client[is_aggregation_expected]': 'false',
        'elements_options_client[saved_payment_method][enable_save]': 'auto',
        'elements_options_client[saved_payment_method][enable_redisplay]': 'auto',
        'key': publishable_key,
        '_stripe_version': STRIPE_API_VERSION,
    }
    try:
        response = context.request.post(STRIPE_INIT_BASE + sid + '/init', form=form, timeout=20000,
                                        headers={'Authorization': 'Bearer ' + publishable_key,
                                                 'Content-Type': 'application/x-www-form-urlencoded'})
        data = response.json()
    except Exception:
        return ''
    if not isinstance(data, dict):
        return ''
    hosted = data.get('stripe_hosted_url') or data.get('hosted_url') or data.get('url') or ''
    return hosted if isinstance(hosted, str) else ''


def checkout_payment_url(context, data, has_web_cookie):
    """Custom (embedded) sessions open the in-account checkout page; hosted
    sessions use the reliable link chain: complete hosted link > Stripe init >
    client_secret fragment > response URL > in-account wrapper (needs cookie)."""
    tag = data.get('tag')
    ui_mode = data.get('checkout_ui_mode')
    if tag == 'custom_checkout_session' or ui_mode == 'custom':
        sid = checkout_session_id(data)
        if sid and has_web_cookie:
            entity = data.get('processor_entity')
            entity = entity.strip() if isinstance(entity, str) and entity.strip() else 'openai_llc'
            return CHECKOUT_WRAPPER_BASE + entity + '/' + sid
        return ''
    sid = checkout_session_id(data)
    url = data.get('url')
    url = url if isinstance(url, str) else ''
    if url and '#fid=' in url:
        return url
    if sid:
        key = data.get('publishable_key')
        key = key.strip() if isinstance(key, str) and key.strip() else STRIPE_PUBLISHABLE_KEY_FALLBACK
        hosted = stripe_init_hosted_url(context, sid, key)
        if hosted:
            return hosted.replace('checkout.stripe.com', 'pay.openai.com')
        fragment = client_secret_fragment(data, sid)
        if fragment:
            return 'https://pay.openai.com/c/pay/' + sid + fragment
    if url:
        return url
    if has_web_cookie and sid:
        entity = data.get('processor_entity')
        entity = entity.strip() if isinstance(entity, str) and entity.strip() else 'openai_llc'
        return f'https://chatgpt.com/checkout/{entity}/{sid}'
    return ''


def upgrade_via_official_ui(page):
    """Click the official Plus upgrade CTA so the native front-end (with its
    sentinel token, device id, and IP-based billing) creates the checkout itself.
    Returns True once the in-account checkout page is reached."""
    scope = page
    try:
        dialog = page.locator('[role="dialog"]').first
        if dialog.is_visible():
            scope = dialog
    except Exception:
        pass
    clicked = False
    for pattern in UPGRADE_BUTTON_PATTERNS:
        try:
            buttons = scope.get_by_role('button', name=re.compile(pattern, re.I))
            buttons.first.wait_for(timeout=2500)
        except Exception:
            continue
        try:
            buttons.first.click(timeout=5000)
            clicked = True
            break
        except Exception:
            continue
    if not clicked:
        return False
    try:
        page.wait_for_url('**/checkout/**', timeout=15000)
        return True
    except Exception:
        pass
    # The checkout view can also render in place without a URL change.
    try:
        state = page.evaluate("""() => ({
          card_fields: document.querySelectorAll('[data-elements-stable-field-name], input[name="cardNumber"], input[autocomplete="cc-number"]').length,
          heading: /configure your plan|配置你的方案/i.test((document.body && document.body.innerText || '').slice(0, 4000)),
        })""")
        if isinstance(state, dict) and (state.get('card_fields') or state.get('heading')):
            return True
    except Exception:
        pass
    return False


def check_chatgpt_page_login(page, page_name):
    url = urlsplit(page.url)
    if url.scheme != 'https' or url.hostname != 'chatgpt.com':
        raise OrderOpenError(f'打开{page_name}时跳转离开了 ChatGPT。')
    if url.path.rstrip('/') in ('/login', '/auth/login', '/auth/error'):
        raise OrderOpenError(f'{page_name}要求重新登录（跳转到登录或认证错误页）。')
    if page.get_by_text(CHATGPT_LOGIN_PROMPT).filter(visible=True).count():
        raise OrderOpenError(f'{page_name}要求重新登录（网页显示会话过期提示）。')


def open_order(browser, job, *, session_only=False, diagnose_session=False):
    expires = datetime.fromisoformat(job['expires']).timestamp()
    if expires <= time.time():
        raise OrderOpenError('订单登录资料已过期，请让账号本人重新确认。')
    if diagnose_session:
        print('会话诊断 · 订单提交的会话仍在本站保留期限内。')
    cookie_mode = bool(job.get('sessionToken'))
    context = None
    stage = '启动或清理专用浏览器'
    try:
        if getattr(browser, '_payment_browser', False) is True:
            context = browser.new_context(accept_downloads=False, proxy=job.get('proxy'))
        else:
            context = browser.new_context(accept_downloads=False, proxy=playwright_proxy(job.get('proxy')))
            forbid_saving_payment(context)
        start_recording = getattr(context, 'start_recording', None)
        if callable(start_recording):
            start_recording(str(job.get('order_id') or ''))
        stage = '写入 ChatGPT 登录 Cookie'
        if cookie_mode:
            cookies = chatgpt_session_cookies(job['sessionToken'], expires)
            context.add_cookies(cookies)
            if diagnose_session:
                print(f'会话诊断 · 浏览器接受了 {len(cookies)} 条 Cookie 的写入请求。')
        elif diagnose_session:
            print('会话诊断 · 订单未提供网页 Cookie，将仅用 accessToken 核对身份并创建官方支付单。')
        stage = '创建订单标签页'
        page = context.new_page()
        # Start on a non-account page; do not display chats before checking identity.
        stage = '连接 ChatGPT'
        page.goto('https://chatgpt.com/robots.txt', wait_until='domcontentloaded', timeout=45000)
        stage = '检查登录状态'
        if cookie_mode:
            verify_chatgpt_session(page, job)
        else:
            verify_access_token(page, job)
        if isinstance(context, PaymentContext):
            # 取消续费接口要求与登录会话一致的 account_id；订单身份已核对。
            context.account_id = str(job.get('account_id') or '')
        if diagnose_session:
            print('会话诊断 · 订单账户身份核对通过。')
        if session_only:
            if not cookie_mode:
                print('该订单未提供网页 Cookie：身份已通过官方接口核对，没有网页登录态可展示。')
                return context, expires
            page_name = 'ChatGPT 首页'
            stage = f'打开 {page_name}'
            response = page.goto('https://chatgpt.com/', wait_until='domcontentloaded', timeout=45000)
            if response is not None and response.status >= 400:
                raise OrderOpenError(f'{page_name}返回 HTTP {response.status}。')
            if diagnose_session and response is not None:
                print(f'会话诊断 · {page_name}导航返回 HTTP {response.status}。')
            stage = f'核对 {page_name}登录状态'
            # Observe the page briefly so client-side login prompts can render after navigation.
            page.wait_for_timeout(3000)
            check_chatgpt_page_login(page, page_name)
            verify_chatgpt_session(page, job)
            check_chatgpt_page_login(page, page_name)
            if diagnose_session:
                print('会话诊断 · 页面加载后账户仍匹配，本次会话验证通过。')
            return context, expires
        if cookie_mode:
            # 首选路径：官方定价弹窗里点击升级，由官方前端（含 sentinel 令牌、设备 ID、
            # 按 IP 计费）自行创建支付单，支付表单内嵌在 chatgpt.com 页内。
            stage = '打开官方升级入口'
            response = page.goto(PRICING_MODAL_URL, wait_until='domcontentloaded', timeout=45000)
            if response is not None and response.status >= 400:
                raise OrderOpenError(f'官方升级入口返回 HTTP {response.status}。')
            if diagnose_session and response is not None:
                print(f'会话诊断 · 官方升级入口导航返回 HTTP {response.status}。')
            # Observe the page briefly so the pricing modal can render client-side.
            page.wait_for_timeout(3000)
            stage = '核对官方升级入口登录状态'
            check_chatgpt_page_login(page, 'ChatGPT 升级入口')
            stage = '点击官方升级按钮'
            official = False
            try:
                official = upgrade_via_official_ui(page)
            except Exception:
                official = False
            if official:
                if diagnose_session:
                    print('建单诊断 · 官方界面已自行创建支付单并进入内嵌支付页（未手工调用建单接口）。')
                stage = '核对支付页登录状态'
                page.wait_for_timeout(3000)
                check_chatgpt_page_login(page, '支付页')
                verify_chatgpt_session(page, job)
                check_chatgpt_page_login(page, '支付页')
                if diagnose_session:
                    print('会话诊断 · 支付页上账户仍匹配。')
                return context, expires
            if diagnose_session:
                print('建单诊断 · 未能通过官方界面进入支付页，回退为接口建单（Cookie 认证，无 Bearer，逐字段对齐官方请求）。')
        stage = '创建官方支付单'
        settings = checkout_settings(page)
        body = official_checkout_body(settings) if cookie_mode else hosted_checkout_body(settings)
        try:
            data = chatgpt_checkout(page, job, body, bearer=not cookie_mode)
            if diagnose_session:
                print(f"建单诊断 · 官方响应字段：{', '.join(sorted(data)) or '（空）'}")
                if cookie_mode:
                    print(f"建单诊断 · 账单地区：{settings['country']}/{settings['currency']}")
            pay_url = checkout_payment_url(context, data, cookie_mode)
            if not pay_url:
                raise CheckoutError('官方响应里没有可用的支付链接')
            if diagnose_session:
                print(f'建单诊断 · 支付链接（仅显示在本终端，可复制到其他浏览器打开）：{pay_url}')
        except CheckoutError as error:
            if not cookie_mode:
                raise OrderOpenError(f'{error}。该订单没有网页 Cookie，窗口里也无法手动升级。') from None
            # 接口建单失败时不再跳转账单页：窗口已停在官方升级入口，管理员手动点击升级即可。
            raise OrderOpenError(
                f'接口建单未成功（{error}）。网页已停在官方升级入口，可在窗口中手动点击升级完成付款。') from None
        stage = '打开支付页'
        response = page.goto(pay_url, wait_until='domcontentloaded', timeout=45000)
        if response is not None and response.status >= 400:
            raise OrderOpenError(f'支付页返回 HTTP {response.status}。')
        if cookie_mode:
            stage = '核对支付页登录状态'
            # Observe the page briefly so client-side login prompts can render after navigation.
            page.wait_for_timeout(3000)
            check_chatgpt_page_login(page, '支付页')
            verify_chatgpt_session(page, job)
            check_chatgpt_page_login(page, '支付页')
            if diagnose_session:
                print('会话诊断 · 页面加载后账户仍匹配，本次会话验证通过。')
        elif diagnose_session:
            # 诊断模式：报告最终落地页与 Stripe 支付表单加载情况；检查失败不影响订单窗口。
            print(f'支付页诊断 · 最终页面：{page.url}')
            try:
                page.wait_for_timeout(3000)
                state = page.evaluate("""() => ({
                  stripe_global: typeof window.Stripe !== 'undefined',
                  stripe_frames: document.querySelectorAll('iframe[src*="stripe.com"]').length,
                  card_fields: document.querySelectorAll('[data-elements-stable-field-name], input[name="cardNumber"], input[autocomplete="cc-number"]').length,
                })""")
                state = state if isinstance(state, dict) else {}
                print(f"支付页诊断 · Stripe 全局脚本：{'已加载' if state.get('stripe_global') else '未加载'}；"
                      f"Stripe iframe：{state.get('stripe_frames', 0)} 个；卡号输入字段：{state.get('card_fields', 0)} 个。")
            except Exception:
                print('支付页诊断 · 页面内加载检查未完成（不影响订单窗口）。')
        return context, expires
    except (Exception, KeyboardInterrupt) as error:
        if isinstance(error, KeyboardInterrupt):
            if context is not None:
                try:
                    context.close()
                except Exception:
                    print('订单窗口清理失败，请退出助手并关闭专用 Chrome 后再试。')
            raise
        # 失败时保留已打开的窗口，管理员可直接手动接手；窗口随后台登记结果或助手退出关闭。
        if isinstance(error, (OrderOpenError, CheckoutError)):
            error.context = context
            raise
        wrapped = OrderOpenError(f'{stage}失败（{browser_error_detail(error)}）。')
        wrapped.context = context
        raise wrapped from None


def startup_request(api, stage, path, data=None):
    try:
        return api.request(path, data)
    except ApiError as error:
        raise ApiError(error.status, f'{stage}失败：{error.message.rstrip("。.")}') from None
    except (ValueError, AttributeError):
        raise SystemExit(f'{stage}失败：服务器返回的内容格式不正确。') from None
    except (OSError, http.client.HTTPException) as error:
        reason = getattr(error, 'reason', error)
        if isinstance(reason, TimeoutError):
            detail = '连接超时'
        elif isinstance(reason, ssl.SSLCertVerificationError):
            detail = 'HTTPS 证书校验失败'
        else:
            detail = '网络连接中断或服务器未响应'
        raise SystemExit(f'{stage}失败：{detail}。') from None


AGENT_TOKEN_PATH = os.path.join(os.path.expanduser('~'), '.agentrecharge', 'agent-token.json')
PAIRING_WAIT_SECONDS = 620


def load_agent_token(server):
    try:
        with open(AGENT_TOKEN_PATH, encoding='utf-8') as handle:
            entry = json.load(handle).get(server)
    except (OSError, ValueError, AttributeError):
        return ''
    return entry['token'] if isinstance(entry, dict) and isinstance(entry.get('token'), str) and entry['token'] else ''


def save_agent_token(server, token):
    data = {}
    try:
        with open(AGENT_TOKEN_PATH, encoding='utf-8') as handle:
            loaded = json.load(handle)
        if isinstance(loaded, dict):
            data = loaded
    except (OSError, ValueError):
        pass
    data[server] = {'token': token}
    try:
        os.makedirs(os.path.dirname(AGENT_TOKEN_PATH), mode=0o700, exist_ok=True)
        descriptor = os.open(AGENT_TOKEN_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
            json.dump(data, handle)
    except OSError:
        print('警告：配对凭据保存失败，下次启动需要重新配对。')


def pair_device(api):
    """首次使用（或凭据失效后）配对：终端不输入任何凭据，由管理员在后台点击确认。"""
    pairing = startup_request(api, '发起助手配对', 'ops/browser/pair/start', {})
    code, pair_id = pairing.get('code'), pairing.get('pair_id')
    if not isinstance(code, str) or not code or not isinstance(pair_id, str) or not pair_id:
        raise SystemExit('发起助手配对失败：后台未返回配对码。')
    print(f'配对码 {code}：请登录后台 →「连接助手」，核对配对码一致后点击「确认配对」。本终端不需要输入密码或验证码。')
    deadline = time.time() + PAIRING_WAIT_SECONDS
    while time.time() < deadline:
        time.sleep(2)
        try:
            result = api.request('ops/browser/pair/wait', {'pair_id': pair_id})
        except ApiError as error:
            if error.status in (404, 410):
                raise SystemExit('配对请求已失效或已完成，请重新启动助手。') from None
            continue  # 节流或瞬时错误：继续等待
        except (OSError, http.client.HTTPException):
            continue  # 网络抖动：继续等待
        token, agent = result.get('token'), result.get('agent_id')
        if result.get('status') == 'approved' and isinstance(token, str) and token and isinstance(agent, str) and agent:
            api.agent_token = token
            save_agent_token(api.server, token)
            print('配对成功。凭据已保存到本机 ~/.agentrecharge/agent-token.json，之后启动无需再次配对。')
            return agent
    raise SystemExit('等待配对确认超时，请重新启动助手。')


def connect(api):
    startup_request(api, '连接后台', 'session')
    token = load_agent_token(api.server)
    if token:
        api.agent_token = token
        try:
            agent = startup_request(api, '助手配对验证', 'ops/browser/register', {}).get('agent_id')
            if isinstance(agent, str) and agent:
                return agent
        except ApiError:
            api.agent_token = ''
            print('已保存的助手配对已失效，需要重新配对。')
    return pair_device(api)


def maybe_cancel_renewal(payment, order_id, state, directory=None):
    """付款成功后关闭本单账户的自动续费；每单只尝试一次。

    没有可靠的付款成功信号时不动作，避免取消与本单无关的订阅；本函数不抛出
    异常，取消失败只影响续费处理，不会关闭或释放订单窗口。
    """
    if state.get('renewal'):
        return None
    if os.environ.get('ASSISTANT_AUTO_CANCEL_RENEWAL', '1') == '0':
        return None
    try:
        signal = getattr(payment, 'payment_paid_signal', None)
    except Exception:
        return None
    if not signal:
        return None
    state['renewal'] = 'started'
    try:
        result = cancel_after_payment(payment, order_id, directory or NETWORK_LOG_DIR,
                                      account_id=getattr(payment, 'account_id', ''))
    except Exception as error:
        result = {'status': 'manual',
                  'detail': f'自动取消续费失败：{browser_error_detail(error)}', 'url': ''}
    state['renewal'] = result.get('status') or 'manual'
    prefix = f'订单 {str(order_id)[:8]}'
    status = result.get('status')
    if status == 'cancelled':
        print(f'{prefix}：{result.get("detail") or "已关闭自动续费"}。')
    elif status == 'already':
        print(f'{prefix}：订阅已处于不续费状态。')
    elif status == 'not_needed':
        print(f'{prefix}：账户当前没有有效订阅，无需取消续费。')
    else:
        if result.get('url'):
            print(f'{prefix}：自动关闭续费未完成（{result.get("detail")}）。'
                  'Billing 页面已保留，请在窗口里手动取消。')
        else:
            print(f'{prefix}：自动关闭续费未完成（{result.get("detail")}）。'
                  '请手动打开 chatgpt.com/settings/billing 取消续费。')
    return result


def run(api, browser_mode='temporary', browser_channel='chrome', *, session_only=False, diagnose_session=False):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SystemExit('请先安装 requirements-browser.txt（仅管理员电脑需要）。')
    agent = connect(api)
    browser_name = 'Microsoft Edge' if browser_channel == 'msedge' else 'Google Chrome'
    print('助手已连接。现在可在后台订单中点击「创建支付单并打开支付页」。')
    print('助手会核对账户身份、以客户身份调用官方 checkout 接口创建 Stripe 支付单并打开支付页；不自动支付。')
    if session_only:
        print('仅加载会话：核对订单账户后打开 ChatGPT 首页。')
    if diagnose_session:
        print('诊断模式：建单响应、支付链接与支付页加载情况只显示在本终端，不回传服务器。')
    if browser_mode == 'payment':
        print('付款模式：复用本机 Google/付款设置，一次仅处理一单。')
        print('订单结束时清理本单网站会话，付款窗口保持打开，下一单直接复用该窗口；浏览器资料保存在本机 .payment-browser/，不执行付款。')
        print(f'网络记录：每单请求/响应实时写入 {NETWORK_LOG_DIR}（本地 0600，卡号/CVC/凭据字段落盘前打码）；'
              '付款成功后的整页刷新会被拦下以保留页面。')
        print('自动续费：检测到本单付款成功后，助手会在独立标签页取消该账户的自动续费（当月权益保留到到期日）；'
              '失败时保留 Billing 页面请手动处理，可用 ASSISTANT_AUTO_CANCEL_RENEWAL=0 关闭。')
        print('付款提醒：账单地址国家必须与浏览器出口国一致；用 Google Pay 时，钱包里这张卡的账单地址也要改成同一国。')
        print('付款信息安全：支付确认会强制不保存付款信息（save_payment_method_for_reuse=false），'
              '即使页面上的「日后购买时使用」被勾选也不会保存。')
    else:
        print(f'临时模式（{browser_name}）：每单使用独立会话，订单结束后清理。Ctrl+C 结束并关闭全部临时窗口。')
        print('临时模式不保留 Google 登录或付款资料；如需常驻 Google 账号与自动填卡，先运行 --setup-payment-browser 配置一次，再用 --browser-mode payment 接单。')
    profile_manager = payment_profile_lock() if browser_mode == 'payment' else nullcontext()
    with sync_playwright() as p, profile_manager as profile:
        browser = PaymentBrowser(p.chromium, profile) if browser_mode == 'payment' else None
        capacity = 1 if browser_mode == 'payment' else 3
        contexts = []
        renewals = {}
        try:
            while True:
                if browser_mode == 'temporary' and browser is not None and not browser.is_connected():
                    browser = None
                    contexts.clear()
                kept = []
                for order_id, context, expires in contexts:
                    try:
                        if browser_mode == 'payment':
                            state = renewals.setdefault(order_id, {})
                            maybe_cancel_renewal(context, order_id, state)
                        try:
                            current = api.request('ops/orders/'+order_id)['order']
                            status, credential = current['status'], current['credential_available']
                        except ApiError as error:
                            if error.status in (401, 403):
                                raise
                            status = None  # 服务器暂时不可用：保留窗口，下一轮重试。
                        except (OSError, http.client.HTTPException, ValueError, KeyError):
                            status = None  # 网络抖动或响应异常：下一轮重试。
                        if status is None:
                            kept.append((order_id, context, expires))
                            continue
                        done = (not context.pages or expires <= time.time()
                                or not credential or status != 'processing')
                        if done and browser_mode == 'payment':
                            browser.release(context)  # 清理本单会话，付款窗口保持打开。
                            renewals.pop(order_id, None)
                        elif done:
                            context.close()
                        else:
                            kept.append((order_id, context, expires))
                    except ApiError:
                        context.close()
                        renewals.pop(order_id, None)
                        raise
                    except Exception:
                        if browser_mode == 'payment':
                            browser.release(context)
                        else:
                            context.close()
                        renewals.pop(order_id, None)
                contexts = kept
                if len(contexts) < capacity:
                    job = api.request('ops/browser/claim', {'agent_id': agent})['job']
                else:
                    api.request('ops/browser/heartbeat', {'agent_id': agent})
                    job = None
                if job:
                    context = None
                    try:
                        if browser_mode == 'temporary' and (browser is None or not browser.is_connected()):
                            try:
                                browser = p.chromium.launch(channel=browser_channel, headless=False)
                            except Exception as error:
                                raise OrderOpenError(
                                    f'启动独立 {browser_name} 失败（{browser_error_detail(error)}）。'
                                    f'请确认本机已安装 {browser_name}。'
                                ) from None
                        context, expires = open_order(browser, job, session_only=session_only,
                                                      diagnose_session=diagnose_session)
                        api.request('ops/browser/report', {'agent_id': agent, 'launch_id': job['id'], 'status': 'opened'})
                        contexts.append((job['order_id'], context, expires))
                        result = ('已加载 ChatGPT 首页。' if session_only else
                                  '已打开支付页。请在页面核对邮箱、方案与金额后手动付款并登记。')
                        print(f"订单 {job['order_id'][:8]}：账户已核对，{result}")
                    except Exception as error:
                        keep_context = getattr(error, 'context', None) or context
                        if keep_context is not None:
                            # 失败不关窗：管理员可在保留的窗口里手动接手本单。
                            contexts.append((job['order_id'], keep_context,
                                             datetime.fromisoformat(job['expires']).timestamp()))
                        try:
                            api.request('ops/browser/report', {'agent_id': agent, 'launch_id': job['id'], 'status': 'failed'})
                        except Exception:
                            pass
                        reason = (str(error) if isinstance(error, OrderOpenError)
                                  else f'向后台登记浏览器结果失败（HTTP {error.status}）。' if isinstance(error, ApiError)
                                  else '向后台登记浏览器结果失败。')
                        print(f'订单打开失败：{reason} 助手未执行支付。')
                        if keep_context is not None:
                            if browser_mode == 'payment':
                                print('网页窗口已保留，可在窗口中手动继续本单；在后台登记本单结果后会清理本单页面，付款窗口保持打开。')
                            else:
                                print('网页窗口已保留，可在窗口中手动继续本单；在后台登记本单结果后窗口会自动关闭，也可直接手动关闭窗口。')
                        if isinstance(error, ApiError) and error.status in (401, 403):
                            raise
                    finally:
                        job.clear()
                if contexts and contexts[0][1].pages:
                    try:
                        contexts[0][1].pages[0].wait_for_timeout(3000)
                    except Exception:
                        pass  # Let the next iteration handle a manually closed window.
                else:
                    time.sleep(3)
        finally:
            for _, context, _ in contexts:
                context.close()
            if browser is not None:
                browser.close()


def main():
    parser = argparse.ArgumentParser(description='管理员本机浏览器助手；临时或付款专用模式，不执行付款')
    parser.add_argument('--server', help='你自己的服务地址，如 https://recharge.example.com')
    parser.add_argument('--browser-mode', choices=('temporary', 'payment'), default='temporary',
                        help='temporary：每单临时窗口（默认）；payment：保留本机 Google/付款设置，一次一单')
    parser.add_argument('--browser-channel', choices=('chrome', 'msedge'), default='chrome',
                        help='临时订单窗口使用 chrome（默认）或 msedge（Microsoft Edge）')
    parser.add_argument('--session-only', action='store_true', help='核对订单账户后打开 ChatGPT 首页')
    parser.add_argument('--diagnose-session', action='store_true', help='在本地终端显示建单、支付链接与支付页加载的诊断信息')
    parser.add_argument('--setup-payment-browser', action='store_true', help='首次手动配置付款浏览器，无需管理员登录')
    parser.add_argument('--export-har', nargs='+', metavar='JSONL', help='把本地网络记录导出为标准 HAR 文件（可一次多个）')
    parser.add_argument('-o', '--output', help='--export-har 的 HAR 保存路径')
    args = parser.parse_args()
    if args.export_har:
        if not args.output:
            parser.error('--export-har 需要配合 -o/--output 指定 HAR 保存路径。')
        count = export_har(args.export_har, args.output)
        print(f'已导出 {count} 条请求/响应到 {args.output}。')
        return
    if not args.setup_payment_browser and not args.server:
        parser.error('运行助手需要 --server；首次配置可单独使用 --setup-payment-browser。')
    if args.browser_channel == 'msedge' and (args.browser_mode == 'payment' or args.setup_payment_browser):
        parser.error('--browser-channel msedge 适用于临时模式。')
    if (args.session_only or args.diagnose_session) and args.setup_payment_browser:
        parser.error('--session-only 和 --diagnose-session 需要使用 --server 运行接单助手。')
    try:
        if args.setup_payment_browser:
            with payment_profile_lock() as profile:
                setup_payment_browser(profile)
        else:
            run(Api(args.server), args.browser_mode, args.browser_channel, session_only=args.session_only,
                diagnose_session=args.diagnose_session)
    except KeyboardInterrupt:
        print('\n助手已退出，浏览器窗口已关闭。')
    except ValueError as exc:
        print(str(exc))
    except ImportError:
        print('请先安装 requirements-browser.txt（仅管理员电脑需要）。')
    except ApiError as exc:
        print(f'连接已停止（HTTP {exc.status}）：{exc.message}。请重新运行并验证身份。')
    except Exception:
        print('助手无法连接或启动浏览器。请检查服务器地址、网络和本机浏览器；没有执行支付。')


if __name__ == '__main__':
    main()
