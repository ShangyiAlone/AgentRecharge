#!/usr/bin/env python3
"""Operator browser companion with temporary and local payment profiles."""
import argparse
import fcntl
import getpass
import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from contextlib import contextmanager, nullcontext
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit


PAYMENT_PROFILE = Path(__file__).resolve().parents[1] / '.payment-browser'
GOOGLE_DOMAINS = ('google.com', 'google.com.hk', 'google.cn')
ORDER_ORIGINS = {'https://chatgpt.com', 'https://chat.openai.com',
                 'https://auth.openai.com', 'https://auth0.openai.com',
                 'https://checkout.stripe.com', 'https://billing.stripe.com',
                 'https://js.stripe.com', 'https://hooks.stripe.com'}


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


class NativeChrome:
    """Own a normal Chrome process in our private profile, never the daily profile."""
    def __init__(self, profile):
        self.profile = profile
        self.process = None

    def start(self, debugging=False):
        prepare_payment_profile(self.profile)
        args = [chrome_executable(), f'--user-data-dir={self.profile}',
                '--no-first-run', '--no-default-browser-check', '--new-window']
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


class PaymentContext:
    """Keep Google/payment preferences while cleaning order website sessions."""
    def __init__(self, context, shutdown=None):
        self.context = context
        self.shutdown = shutdown
        self.closed = False
        self.origins = set(ORDER_ORIGINS)
        context.on('close', self._on_close)
        context.on('request', self._record_origin)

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
    """One persistent local Chrome context per order; never share concurrent orders."""
    def __init__(self, chromium, profile):
        self.chromium, self.profile = chromium, profile
        self.active = None
        self.failed = False
        self.native = None
        self.connection = None

    def _shutdown(self):
        try:
            if self.connection:
                self.connection.close()
        finally:
            if self.native:
                self.native.close()

    def new_context(self, **_):
        if self.failed:
            raise ValueError('付款浏览器清理失败，请退出助手后重试。')
        if self.active and not self.active.closed:
            raise ValueError('付款浏览器一次只能处理一个订单。')
        self.native = NativeChrome(self.profile)
        try:
            self.native.start(debugging=True)
            self.connection = self.chromium.connect_over_cdp(self.native.endpoint(), timeout=20000)
            context = self.connection.contexts[0]
            self.active = PaymentContext(context, shutdown=self._shutdown)
            self.active.clear_order_data()
        except Exception:
            self.failed = True
            self._shutdown()
            raise
        return self.active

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

    def request(self, path, data=None):
        headers = {'Origin': self.server, 'Accept': 'application/json',
                   # Cloudflare 对 Python 默认签名（Python-urllib）返回 1010 封禁；
                   # 助手是一方管理工具，使用专属 UA 标识以通过浏览器签名检查。
                   'User-Agent': 'AgentRecharge-FulfillmentBrowser/1.0'}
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
    return (isinstance(actual, dict) and actual.get('email', '').casefold() == expected['email'].casefold()
            and actual.get('account_id') == expected['account_id'])


def open_order(browser, job):
    expires = datetime.fromisoformat(job['expires']).timestamp()
    if expires <= time.time():
        raise ValueError('expired credential')
    context = browser.new_context(accept_downloads=False)
    try:
        context.add_cookies([{'name': '__Secure-next-auth.session-token', 'value': job['sessionToken'],
            'domain': '.chatgpt.com', 'path': '/', 'secure': True, 'httpOnly': True,
            'sameSite': 'Lax', 'expires': expires}])
        page = context.new_page()
        # Start on a non-account page; do not display chats before checking identity.
        page.goto('https://chatgpt.com/robots.txt', wait_until='domcontentloaded', timeout=45000)
        actual = page.evaluate("""async () => {
          const r = await fetch('https://chatgpt.com/api/auth/session', {credentials:'include',cache:'no-store'});
          if (!r.ok) return null;
          const d = await r.json();
          return {email:d.user?.email,account_id:d.account?.id};
        }""")
        if not verified_identity(actual, job):
            raise ValueError('identity could not be verified')
        page.goto('https://chatgpt.com/settings/billing?source=chatgpt_web_merged#pricing', wait_until='domcontentloaded', timeout=45000)
        if urlsplit(page.url).hostname != 'chatgpt.com':
            raise ValueError('unexpected login redirect')
        return context, expires
    except Exception:
        context.close()
        raise


def run(api, browser_mode='temporary'):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SystemExit('请先安装 requirements-browser.txt（仅管理员电脑需要）。')
    api.request('session')
    username = input('管理员账号: ').strip()
    password = getpass.getpass('管理员密码: ')
    totp = getpass.getpass('新的动态验证码（已用于网页登录的验证码不可重复）: ')
    api.request('admin/login', {'username': username, 'password': password, 'totp': totp})
    del password, totp
    agent = api.request('ops/browser/register', {})['agent_id']
    print('助手已连接。现在可在后台订单中点击「在专用浏览器打开 GPT」。')
    if browser_mode == 'payment':
        print('付款模式：复用本机 Google/付款设置，一次仅处理一单。请登记本单结果后再打开下一单。')
        print('订单结束或退出时清理网站会话；浏览器资料保存在本机 .payment-browser/，不执行付款。')
    else:
        print('临时模式：不保存用户会话到磁盘；验证失败会关闭窗口。Ctrl+C 结束并关闭全部临时窗口。')
    profile_manager = payment_profile_lock() if browser_mode == 'payment' else nullcontext()
    with sync_playwright() as p, profile_manager as profile:
        # Use installed Chrome; do not hide automation or bypass platform checks.
        browser = (PaymentBrowser(p.chromium, profile) if browser_mode == 'payment'
                   else p.chromium.launch(channel='chrome', headless=False))
        capacity = 1 if browser_mode == 'payment' else 3
        contexts = []
        try:
            while True:
                kept = []
                for order_id, context, expires in contexts:
                    try:
                        current = api.request('ops/orders/'+order_id)['order']
                        if not context.pages or expires <= time.time() or not current['credential_available'] or current['status'] != 'processing':
                            context.close()
                        else:
                            kept.append((order_id, context, expires))
                    except ApiError:
                        context.close()
                        raise
                    except Exception:
                        context.close()
                contexts = kept
                if len(contexts) < capacity:
                    job = api.request('ops/browser/claim', {'agent_id': agent})['job']
                else:
                    api.request('ops/browser/heartbeat', {'agent_id': agent})
                    job = None
                if job:
                    context = None
                    try:
                        context, expires = open_order(browser, job)
                        api.request('ops/browser/report', {'agent_id': agent, 'launch_id': job['id'], 'status': 'opened'})
                        contexts.append((job['order_id'], context, expires))
                        print('订单 '+job['order_id'][:8]+'：账户已核对，账单页已打开。请手动核实支付，付款后回后台登记。')
                    except Exception:
                        if context:
                            context.close()
                        try:
                            api.request('ops/browser/report', {'agent_id': agent, 'launch_id': job['id'], 'status': 'failed'})
                        except Exception:
                            pass
                        print('订单打开失败：会话可能失效、账户不符或需要额外验证。未执行支付，请在后台检查。')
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
            browser.close()


def main():
    parser = argparse.ArgumentParser(description='管理员本机浏览器助手；临时或付款专用模式，不执行付款')
    parser.add_argument('--server', help='你自己的服务地址，如 https://ai.ringguard.app')
    parser.add_argument('--browser-mode', choices=('temporary', 'payment'), default='temporary',
                        help='temporary：每单临时窗口（默认）；payment：保留本机 Google/付款设置，一次一单')
    parser.add_argument('--setup-payment-browser', action='store_true', help='首次手动配置付款浏览器，无需管理员登录')
    args = parser.parse_args()
    if not args.setup_payment_browser and not args.server:
        parser.error('运行助手需要 --server；首次配置可单独使用 --setup-payment-browser。')
    try:
        if args.setup_payment_browser:
            with payment_profile_lock() as profile:
                setup_payment_browser(profile)
        else:
            run(Api(args.server), args.browser_mode)
    except KeyboardInterrupt:
        print('\n助手已退出，浏览器窗口已关闭。')
    except ValueError as exc:
        print(str(exc))
    except ImportError:
        print('请先安装 requirements-browser.txt（仅管理员电脑需要）。')
    except ApiError as exc:
        print(f'连接已停止（HTTP {exc.status}）：{exc.message}。请重新运行并验证身份。')
    except Exception:
        print('助手无法连接或启动浏览器。请检查服务器地址、网络及本机 Chrome；没有执行支付。')


if __name__ == '__main__':
    main()
