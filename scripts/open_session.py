#!/usr/bin/env python3
"""管理员一键打开“用户已登录”的充值页面。

用法：
    .venv/bin/python scripts/open_session.py ~/Downloads/session-XXXXXXXX.json
    .venv/bin/python scripts/open_session.py 会话文件.json --browser adspower   # 强制 AdsPower
    .venv/bin/python scripts/open_session.py 会话文件.json --browser chrome    # 强制隔离 Chrome
    .venv/bin/python scripts/open_session.py 会话文件.json --keep              # 保留会话文件

流程：
    1. 运营后台订单详情 → 「下载会话文件」；
    2. 运行本脚本：默认先尝试 AdsPower 本地 API（需 AdsPower 客户端在本机运行），
       按 `AR-订单短号` 命名 profile 并注入会话 Cookie，失败时回退到按订单隔离的
       Chrome 持久化窗口（.session-profiles/<订单>-<平台>/）；
    3. 在打开的页面内核对右上角账号与订单账户一致，再手动完成支付。

安全：
    - 脚本不打印任何令牌明文；身份解析在真实页面内进行（服务器直连平台接口会被风控）；
    - 默认在成功打开后删除会话文件（--keep 可保留）；.session-profiles/ 已加入 .gitignore；
    - 每个订单一个独立 profile，互不串号；订单完成或退款后服务端会立即擦除会话。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROFILE_ROOT = ROOT / '.session-profiles'

PLATFORM_URLS = {'GPT': 'https://chatgpt.com/', 'Claude': 'https://claude.ai/'}


def load_session(path: Path) -> dict:
    if not path.is_file():
        sys.exit(f'找不到会话文件：{path}')
    data = json.loads(path.read_text(encoding='utf-8'))
    if not data.get('cookies') or not data.get('platform'):
        sys.exit('会话文件缺少 platform 或 cookies 字段。')
    return data


def adspower_base() -> tuple[str, str]:
    base = os.environ.get('ADSPOWER_API_URL', 'http://local.adspower.net:50325').rstrip('/')
    key = os.environ.get('ADSPOWER_API_KEY', '')
    return base, key


def ads_get(base: str, key: str, endpoint: str, **params) -> dict:
    query = '&'.join(f'{k}={v}' for k, v in params.items())
    url = f'{base}{endpoint}?{query}' + (f'&api_key={key}' if key else '')
    with urllib.request.urlopen(urllib.request.Request(url, method='GET'), timeout=15) as response:
        return json.loads(response.read().decode())


def ads_post(base: str, key: str, endpoint: str, payload: dict) -> dict:
    url = f'{base}{endpoint}' + (f'?api_key={key}' if key else '')
    request = urllib.request.Request(url, method='POST',
                                     data=json.dumps(payload).encode(),
                                     headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode())


def ads_power_cookie(session: dict) -> dict:
    """AdsPower 的 cookie 格式：{"域名(无点前缀)": [cookie...]}。"""
    grouped: dict[str, list] = {}
    for cookie in session['cookies']:
        grouped.setdefault(cookie['domain'].lstrip('.'), []).append(cookie)
    return grouped


def open_with_adspower(session: dict, order_tag: str) -> bool:
    base, key = adspower_base()
    try:
        status = ads_get(base, key, '/status')
    except (urllib.error.URLError, OSError, ValueError):
        return False
    if status.get('code') != 0:
        return False
    name = f'AR-{order_tag}'
    listing = ads_get(base, key, '/api/v1/user/list', **{'page': 1, 'page_size': 100, 'name': name,
                                                          'user_name': name})
    profile = next((item for item in (listing.get('data', {}).get('list', {}).get('data')
                                      or listing.get('data', {}).get('list') or [])
                    if isinstance(item, dict) and item.get('name') == name), None)
    cookie_payload = json.dumps(ads_power_cookie(session))
    if profile:
        user_id = profile['user_id']
        result = ads_post(base, key, '/api/v1/user/update', {'user_id': user_id, 'cookie': cookie_payload})
        if result.get('code') != 0:
            print(f'AdsPower 更新 profile 失败：{result.get("msg")}（改用 Chrome 模式请加 --browser chrome）')
            return False
        print(f'已刷新 AdsPower profile：{name}')
    else:
        result = ads_post(base, key, '/api/v1/user/add', {
            'name': name, 'group_id': '0', 'cookie': cookie_payload,
            'user_proxy_config': {'proxy_soft': 'no_proxy'}})
        if result.get('code') != 0:
            print(f'AdsPower 创建 profile 失败：{result.get("msg")}（改用 Chrome 模式请加 --browser chrome）')
            return False
        data = result.get('data') or {}
        user_id = data.get('user_id') or data.get('id')
        if not user_id:
            print(f'AdsPower 未返回 user_id（改用 Chrome 模式请加 --browser chrome）')
            return False
        print(f'已创建 AdsPower profile：{name}')
    launch = ads_get(base, key, '/api/v1/browser/start', **{'user_id': user_id, 'headless': 0})
    if launch.get('code') != 0:
        print(f'AdsPower 打开浏览器失败：{launch.get("msg")}')
        return False
    return True


def open_with_chrome(session: dict, order_tag: str) -> None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        sys.exit('Chrome 模式需要 playwright：请先执行 .venv/bin/pip install playwright')
    platform = session['platform']
    profile_dir = PROFILE_ROOT / f"{order_tag}-{platform.lower()}"
    profile_dir.mkdir(parents=True, exist_ok=True)
    print(f'正在打开隔离 Chrome 窗口（profile：{profile_dir.name}）…')
    with sync_playwright() as p:
        context = None
        last_error: Exception | None = None
        for channel in ('chrome', 'msedge'):
            try:
                context = p.chromium.launch_persistent_context(
                    str(profile_dir), headless=False, viewport=None, channel=channel,
                    args=['--disable-blink-features=AutomationControlled'],
                    ignore_default_args=['--enable-automation'])
                break
            except Exception as error:
                last_error = error
        if context is None:
            try:
                context = p.chromium.launch_persistent_context(
                    str(profile_dir), headless=False, viewport=None)
            except Exception:
                sys.exit(f'无法启动 Chrome/Edge，请确认已安装；最后错误：{last_error}')
        context.add_cookies(session['cookies'])
        page = context.pages[0] if context.pages else context.new_page()
        target = PLATFORM_URLS.get(platform, 'https://chatgpt.com/')
        try:
            page.goto(target, wait_until='domcontentloaded', timeout=60_000)
        except Exception as error:
            print(f'自动打开页面失败（可手动访问 {target}）：{error}')
        identity = ''
        try:
            if platform == 'GPT':
                payload = page.evaluate("fetch('https://chatgpt.com/api/auth/session',{credentials:'include'})"
                                        '.then(r=>r.json())') or {}
                identity = (payload.get('user') or {}).get('email') or ''
                expiry = payload.get('expires') or ''
            else:
                payload = page.evaluate("fetch('https://claude.ai/api/auth/current_account',{credentials:'include'})"
                                        '.then(r=>r.json())') or {}
                identity = ((payload.get('account') or {}).get('email') or payload.get('email') or '')
                expiry = ''
            if identity:
                print(f'登录态校验通过：{identity}' + (f'（会话到期：{expiry}）' if expiry else ''))
            else:
                print('无法自动确认登录态：请在页面右上角目视核对账号是否已登录。')
        except Exception as error:
            print(f'登录态自动校验失败（页面：{page.url}）：{error}；请目视核对。')
        print(f'请在打开的页面内核对账号与订单账户一致，再手动完成支付。Ctrl+C 退出脚本（窗口保持）。')
        try:
            while True:
                page.wait_for_timeout(30_000)
        except KeyboardInterrupt:
            print('\n退出。')
        except Exception:
            print('窗口已关闭。')
        finally:
            try:
                context.close()
            except Exception:
                pass


def main() -> None:
    parser = argparse.ArgumentParser(description='注入用户会话并打开已登录的充值页面')
    parser.add_argument('session_file', type=Path, help='运营后台下载的会话文件')
    parser.add_argument('--browser', choices=['auto', 'adspower', 'chrome'], default='auto')
    parser.add_argument('--keep', action='store_true', help='成功打开后保留会话文件（默认删除）')
    args = parser.parse_args()

    session = load_session(args.session_file)
    order_tag = str(session.get('order_id', 'unknown'))[:8].upper()
    account = session.get('account', '未知')
    platform = session.get('platform', '')
    print(f'订单 {order_tag} · 平台 {platform} · 账户 {account}')

    opened = False
    if args.browser in ('auto', 'adspower'):
        print('尝试通过 AdsPower 本地 API 打开…')
        opened = open_with_adspower(session, order_tag)
        if opened:
            print('已在 AdsPower 浏览器打开：请核对右上角账号与订单账户一致后再付款。')
            print('该 profile 可重复使用；充值完成后可在 AdsPower 中删除。')
    if not opened and args.browser in ('auto', 'chrome'):
        open_with_chrome(session, order_tag)
        opened = True

    if opened:
        if args.keep:
            print(f'会话文件已保留：{args.session_file}（订单结束后请手动删除）')
        else:
            args.session_file.unlink(missing_ok=True)
            print(f'会话文件已删除：{args.session_file}（重开请从订单详情重新下载；--keep 可保留）')
    else:
        print('未成功打开浏览器；会话文件已保留，可修正后重试。')


if __name__ == '__main__':
    main()
