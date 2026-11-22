#!/usr/bin/env python3
"""订单浏览器的本地网络记录与导航保护。

页面跳转、会话过期、DevTools 关闭都不影响记录——监听发生在 Playwright
浏览器上下文层，事件实时追加到本地 JSONL 文件，可随时导出为标准 HAR。
落盘前对卡号、CVC、token/密钥字段以及 Cookie/Authorization 请求头打码；文件权限 0600，
只写本机，不上传服务器。

付款成功后 ChatGPT 会跳转 ``?refresh_account=true`` 触发整页刷新，刷新会
清掉页面里的网络面板与会话状态。NavigationGuard 只拦截这类主文档导航，
保留原页面和已记录的数据，不影响普通请求。
"""
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

DEFAULT_MAX_BODY = 256 * 1024
BLOCKED_NAVIGATION_MARKERS = ('refresh_account=true',)
MASK = '<已打码>'

# 这些响应类型按文本读取正文；事件流/多部分响应只记录头和大小，避免阻塞。
_TEXT_CONTENT = ('json', 'javascript', 'ecmascript', 'xml', 'text/', 'x-www-form-urlencoded', 'graphql')
_MASKED_HEADERS = {'cookie', 'set-cookie', 'authorization', 'proxy-authorization'}
_SAFE_LABEL = re.compile(r'[^0-9A-Za-z_-]+')
_KEY_VALUE = re.compile(
    r'(?i)((?:\[|\b)(?:number|cvc|cvv|security_code|card_number)(?:\]|\b)"?\s*[:=]\s*"?)([^"&,}]+)')
_TOKEN_VALUE = re.compile(
    r'(?i)((?:"?)(?:(?:access|session|refresh|id)[_-]?token|api[_-]?key|secret|password)(?:"?)\s*[:=]\s*"?)([^"&,\s}]+)')
_DIGITS = re.compile(r'(?<!\d)(?:\d[ -]?){11,18}\d(?!\d)')


def _luhn(number):
    total = 0
    for index, char in enumerate(reversed(number)):
        digit = int(char)
        if index % 2:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def mask_text(text):
    """给卡号、CVC 等支付敏感字段打码，其余诊断字段原样保留。"""
    if not text:
        return text

    def _mask_key(match):
        return match.group(1) + MASK

    def _mask_pan(match):
        digits = re.sub(r'[ -]', '', match.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            return MASK
        return match.group(0)

    masked = _KEY_VALUE.sub(_mask_key, text)
    masked = _TOKEN_VALUE.sub(_mask_key, masked)
    return _DIGITS.sub(_mask_pan, masked)


def _mask_headers(headers):
    if not headers:
        return {}
    return {name: (MASK if name.lower() in _MASKED_HEADERS else value)
            for name, value in headers.items()}


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _duration(timing):
    if not isinstance(timing, dict):
        return 0
    end = timing.get('responseEnd')
    if isinstance(end, (int, float)) and end > 0:
        return int(end)
    return 0


class NetworkRecorder:
    """把浏览器上下文里的请求/响应实时追加到本地 JSONL。"""

    def __init__(self, directory, label='', *, max_body=DEFAULT_MAX_BODY):
        self.directory = Path(directory)
        self.label = _SAFE_LABEL.sub('-', str(label or '')).strip('-')[:12] or 'order'
        self.max_body = max_body
        self.path = None
        self.context = None
        self._lock = threading.Lock()

    def start(self, context):
        self.context = context
        context.on('response', self.record)
        context.on('requestfailed', self.record_failed)
        return self

    def stop(self):
        context, self.context = self.context, None
        if context is None:
            return
        for event, handler in (('response', self.record), ('requestfailed', self.record_failed)):
            try:
                context.remove_listener(event, handler)
            except Exception:
                pass

    def record(self, response):
        try:
            self._append(self._entry(response))
        except Exception:
            pass  # 记录失败绝不能影响订单流程。

    def record_failed(self, request):
        try:
            self._append({
                'type': 'failed',
                'ts': _utc_now(),
                'resource_type': getattr(request, 'resource_type', ''),
                'request': {
                    'method': getattr(request, 'method', ''),
                    'url': getattr(request, 'url', ''),
                    'headers': _mask_headers(getattr(request, 'headers', None)),
                    'post_data': mask_text(request.post_data) if getattr(request, 'post_data', None) else None,
                },
                'failure': getattr(request, 'failure', ''),
            })
        except Exception:
            pass

    def _entry(self, response):
        request = response.request
        headers = getattr(response, 'headers', None) or {}
        return {
            'type': 'response',
            'ts': _utc_now(),
            'resource_type': getattr(request, 'resource_type', ''),
            'request': {
                'method': getattr(request, 'method', ''),
                'url': getattr(request, 'url', ''),
                'headers': _mask_headers(getattr(request, 'headers', None)),
                'post_data': mask_text(request.post_data) if getattr(request, 'post_data', None) else None,
            },
            'response': {
                'status': getattr(response, 'status', 0),
                'status_text': getattr(response, 'status_text', ''),
                'headers': _mask_headers(headers),
                'content': self._content(response, headers),
            },
            'timing': getattr(request, 'timing', None),
        }

    def _content(self, response, headers):
        content_type = (headers.get('content-type') or '').lower()
        try:
            size = int(headers.get('content-length') or -1)
        except (TypeError, ValueError):
            size = -1
        content = {'mime_type': content_type, 'size': size}
        if not any(marker in content_type for marker in _TEXT_CONTENT):
            return content
        if 'event-stream' in content_type or 'multipart/' in content_type:
            return content
        if size > self.max_body:
            return content
        try:
            body = response.body()
        except Exception:
            return content
        if not body:
            content['text'] = ''
            return content
        text = body.decode('utf-8', 'replace')
        if len(text) > self.max_body:
            text = text[:self.max_body] + '\n<truncated>'
        if size < 0:
            content['size'] = len(body)
        content['text'] = mask_text(text)
        return content

    def _append(self, entry):
        line = (json.dumps(entry, ensure_ascii=False, default=str) + '\n').encode('utf-8')
        with self._lock:
            if self.path is None:
                self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                try:
                    self.directory.chmod(0o700)
                except OSError:
                    pass
                stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
                self.path = self.directory / f'net-{stamp}-{self.label}.jsonl'
                os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600))
            handle = os.open(self.path, os.O_WRONLY | os.O_APPEND)
            try:
                os.write(handle, line)
            finally:
                os.close(handle)


class NavigationGuard:
    """拦截带指定标记的整页导航，保留当前页面与网络记录。"""

    def __init__(self, context, markers=BLOCKED_NAVIGATION_MARKERS):
        self.markers = tuple(marker for marker in markers if marker)
        self.blocked = []
        self._routes = []
        if not self.markers or os.environ.get('ASSISTANT_BLOCK_NAVIGATION', '1') == '0':
            self.context = None
            return
        self.context = context
        for marker in self.markers:
            pattern = '**/*' + marker + '*'
            handler = self._handler(marker)
            try:
                context.route(pattern, handler)
            except Exception:
                continue
            self._routes.append((pattern, handler))

    @staticmethod
    def is_blocked_navigation(url, markers=BLOCKED_NAVIGATION_MARKERS):
        return any(marker in url for marker in markers if marker)

    def _handler(self, marker):
        def handle(route, request):
            try:
                if request.is_navigation_request() and marker in request.url:
                    self.blocked.append(request.url)
                    # 204 让浏览器忽略这次跳转并保留当前文档；abort 会落到
                    # chrome-error 页面，反而丢失原页面。
                    route.fulfill(status=204)
                else:
                    route.continue_()
            except Exception:
                pass
        return handle

    def close(self):
        context, self.context = self.context, None
        if context is None:
            return
        for pattern, handler in self._routes:
            try:
                context.unroute(pattern, handler)
            except Exception:
                pass
        self._routes = []


def _read_events(path):
    try:
        lines = Path(path).read_text(encoding='utf-8').splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def _har_entry(event):
    request = event.get('request') or {}
    url = request.get('url') or ''
    if not url:
        return None
    response = event.get('response') or {}
    content = response.get('content') or {}
    post_data = request.get('post_data')
    request_headers = request.get('headers') or {}
    mime_type = ''
    for name, value in request_headers.items():
        if name.lower() == 'content-type':
            mime_type = str(value)
            break
    entry = {
        'startedDateTime': event.get('ts') or _utc_now(),
        'time': _duration(request.get('timing')),
        'request': {
            'method': request.get('method') or 'GET',
            'url': url,
            'httpVersion': 'HTTP/2',
            'headers': [{'name': name, 'value': str(value)} for name, value in request_headers.items()],
            'queryString': [{'name': name, 'value': value}
                            for name, value in parse_qsl(urlsplit(url).query, keep_blank_values=True)],
            'cookies': [],
            'headersSize': -1,
            'bodySize': len(post_data.encode('utf-8')) if post_data else 0,
        },
        'response': {
            'status': response.get('status') or 0,
            'statusText': response.get('status_text') or '',
            'httpVersion': 'HTTP/2',
            'headers': [{'name': name, 'value': str(value)}
                        for name, value in (response.get('headers') or {}).items()],
            'cookies': [],
            'content': {
                'size': content.get('size') if isinstance(content.get('size'), int) else -1,
                'mimeType': content.get('mime_type') or '',
            },
            'redirectURL': '',
            'headersSize': -1,
            'bodySize': content.get('size') if isinstance(content.get('size'), int) else -1,
        },
        'cache': {},
        'timings': {'send': 0, 'wait': _duration(request.get('timing')), 'receive': 0},
    }
    if post_data:
        entry['request']['postData'] = {'mimeType': mime_type, 'text': mask_text(post_data)}
    if 'text' in content:
        entry['response']['content']['text'] = mask_text(content['text'])
    return entry


def export_har(paths, output):
    """把一份或多份 JSONL 记录导出为标准 HAR，返回导出的请求条数。"""
    entries = []
    for path in paths:
        for event in _read_events(path):
            if event.get('type') != 'response':
                continue
            entry = _har_entry(event)
            if entry is not None:
                entries.append(entry)
    entries.sort(key=lambda item: item['startedDateTime'])
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(output, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(handle, 'w', encoding='utf-8') as stream:
        json.dump({'log': {'version': '1.2',
                           'creator': {'name': 'AgentRecharge assistant', 'version': '1'},
                           'entries': entries}}, stream, ensure_ascii=False)
    return len(entries)
