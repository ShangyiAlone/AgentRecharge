#!/usr/bin/env python3
"""Operator-only, in-memory browser companion. Never executes a payment."""
import argparse
import getpass
import http.cookiejar
import json
import time
import urllib.error
import urllib.request
from datetime import datetime
from urllib.parse import urlsplit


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


def run(api):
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
    print('不自动支付、不保存用户会话到磁盘；验证失败会关闭窗口。Ctrl+C 结束并关闭全部临时窗口。')
    with sync_playwright() as p:
        # Use installed Chrome; do not hide automation or bypass platform checks.
        browser = p.chromium.launch(channel='chrome', headless=False)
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
                if len(contexts) < 3:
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
                time.sleep(3)
        finally:
            for _, context, _ in contexts:
                context.close()
            browser.close()


def main():
    parser = argparse.ArgumentParser(description='管理员本机临时浏览器助手；不执行付款')
    parser.add_argument('--server', required=True, help='你自己的服务地址，如 https://recharge.example.com')
    args = parser.parse_args()
    try:
        run(Api(args.server))
    except KeyboardInterrupt:
        print('\n助手已退出，临时窗口已关闭。')
    except ApiError as exc:
        print(f'连接已停止（HTTP {exc.status}）：{exc.message}。请重新运行并验证身份。')
    except Exception:
        print('助手无法连接或启动浏览器。请检查服务器地址、网络及本机 Chrome；没有执行支付。')


if __name__ == '__main__':
    main()
