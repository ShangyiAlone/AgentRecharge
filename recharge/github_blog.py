"""GitHub 仓库作为博客的编辑与版本来源。

后台编辑器保存时把 Markdown 提交到 ``content/blog/<slug>.md``，图片提交到
``static/blog/<slug>/``。生产容器是只读文件系统，因此公开页面通过
``/blog/asset/<path>`` 读取本机已有文件，或在缺失时从 GitHub Contents API
取回并缓存在临时目录。未配置 GitHub 时全部降级为数据库存储，方便本地开发。
"""
import base64
import hashlib
import json
import mimetypes
import re
import tempfile
from pathlib import Path
from urllib import error, parse, request

from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

TIMEOUT = 20


class GitHubError(Exception):
    """Configuration, network or API failure surfaced to the editor."""


def configured():
    repo = (settings.GITHUB_BLOG_REPO or '').strip().strip('/')
    return bool(settings.GITHUB_BLOG_TOKEN and '/' in repo)


def _api_url(path):
    repo = settings.GITHUB_BLOG_REPO.strip().strip('/')
    return (f'{settings.GITHUB_BLOG_API.rstrip("/")}/repos/{repo}/contents/'
            f'{parse.quote(path)}')


def _call(method, path, payload=None, allow_missing=False):
    if not configured():
        raise GitHubError('未配置 GitHub 博客仓库，请设置 GITHUB_BLOG_REPO 和 GITHUB_BLOG_TOKEN。')
    data = json.dumps(payload).encode('utf-8') if payload is not None else None
    req = request.Request(_api_url(path), data=data, method=method)
    req.add_header('Accept', 'application/vnd.github+json')
    req.add_header('Authorization', f'Bearer {settings.GITHUB_BLOG_TOKEN}')
    req.add_header('X-GitHub-Api-Version', '2022-11-28')
    req.add_header('User-Agent', 'AgentRecharge')
    if data is not None:
        req.add_header('Content-Type', 'application/json')
    try:
        with request.urlopen(req, timeout=TIMEOUT) as response:
            body = response.read()
    except error.HTTPError as exc:
        if exc.code == 404 and allow_missing:
            return None
        message = ''
        try:
            message = json.loads(exc.read().decode('utf-8')).get('message', '')
        except (ValueError, UnicodeDecodeError):
            pass
        raise GitHubError(f'GitHub 返回 {exc.code}' + (f'：{message}' if message else '')) from None
    except (error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, 'reason', exc)
        raise GitHubError(f'无法连接 GitHub：{reason}') from None
    if not body:
        return {}
    try:
        return json.loads(body)
    except ValueError:
        raise GitHubError('GitHub 返回了无法解析的内容。') from None


def get_file(path):
    """Return ``{'sha', 'text', 'data'}`` or None when the file does not exist."""
    result = _call('GET', path, allow_missing=True)
    if not result or result.get('type') != 'file' or 'content' not in result:
        return None
    try:
        data = base64.b64decode(result['content'])
    except (ValueError, KeyError):
        raise GitHubError('GitHub 文件内容无法解码。') from None
    return {'sha': result.get('sha', ''), 'data': data,
            'text': data.decode('utf-8', 'replace')}


def list_dir(path):
    result = _call('GET', path, allow_missing=True)
    if not result:
        return []
    if isinstance(result, dict):
        return [result]
    return [item for item in result if isinstance(item, dict)]


def put_file(path, data, message, sha=None):
    payload = {
        'message': message,
        'content': base64.b64encode(data).decode('ascii'),
        'branch': settings.GITHUB_BLOG_BRANCH,
    }
    if sha:
        payload['sha'] = sha
    return _call('PUT', path, payload)


def upsert_file(path, data, message):
    current = get_file(path)
    return put_file(path, data, message, current['sha'] if current else None)


def delete_file(path, message):
    current = get_file(path)
    if not current:
        return None
    return _call('DELETE', path, {
        'message': message,
        'sha': current['sha'],
        'branch': settings.GITHUB_BLOG_BRANCH,
    })


def _quoted(value):
    return json.dumps(str(value or ''), ensure_ascii=False)


def render_markdown(title, summary, slug, body, published_at):
    published = published_at.isoformat() if published_at else ''
    header = [
        '---',
        f'title: {_quoted(title)}',
        f'summary: {_quoted(summary)}',
        f'slug: {_quoted(slug)}',
        f'published_at: {_quoted(published)}',
        '---',
    ]
    return '\n'.join(header) + '\n\n' + (body or '').strip() + '\n'


def parse_markdown(text, fallback_slug=''):
    meta = {'title': '', 'summary': '', 'slug': fallback_slug, 'published_at': ''}
    body = text or ''
    if body.startswith('---\n'):
        end = body.find('\n---', 4)
        if end >= 0:
            header = body[4:end]
            body = body[end + 4:].lstrip('\n')
            for line in header.splitlines():
                if ':' not in line:
                    continue
                key, raw = line.split(':', 1)
                key, raw = key.strip(), raw.strip()
                if key not in meta:
                    continue
                if raw.startswith('"'):
                    try:
                        raw = json.loads(raw)
                    except ValueError:
                        raw = raw.strip('"')
                meta[key] = raw
    meta['body'] = body.strip()
    return meta


def markdown_path(slug):
    return f'{settings.GITHUB_BLOG_CONTENT_DIR.strip("/")}/{slug}.md'


def put_post(post, body=None, message=None):
    content = render_markdown(post.title, post.summary, post.slug,
                              post.body if body is None else body, post.published_at)
    return upsert_file(markdown_path(post.slug), content.encode('utf-8'),
                       message or f'blog: save {post.slug}')


def put_image(post, filename, data):
    directory = f'{settings.GITHUB_BLOG_STATIC_DIR.strip("/")}/{post.slug}'
    path = f'{directory}/{filename}'
    current = get_file(path)
    if current is not None and current['data'] == data:
        # 文件名带内容摘要；重复上传同一张图片时直接复用。
        return path
    put_file(path, data, f'blog: upload {post.slug}/{filename}',
             current['sha'] if current else None)
    return path


def delete_image(repo_path, slug):
    delete_file(repo_path, f'blog: delete {slug}/{Path(repo_path).name}')


def asset_url(repo_path):
    relative = repo_path[len('static/'):] if repo_path.startswith('static/') else repo_path
    return '/blog/asset/' + relative


def is_safe_asset_path(path):
    value = str(path or '')
    return (value.startswith('blog/') and '..' not in value and '\\' not in value
            and len(value) <= 240 and not any(part in ('', '.') for part in value.split('/')))


def content_type(path):
    return mimetypes.guess_type(path)[0] or 'application/octet-stream'


def _cache_path(path):
    root = Path(tempfile.gettempdir()) / 'agentrecharge-blog-cache'
    root.mkdir(parents=True, exist_ok=True)
    return root / hashlib.sha256(path.encode('utf-8')).hexdigest()


def pull_posts():
    """Import/update all Markdown files under the content directory into the DB."""
    from .models import BlogPost

    directory = settings.GITHUB_BLOG_CONTENT_DIR.strip('/')
    count = 0
    for item in list_dir(directory):
        name = str(item.get('name') or '')
        if item.get('type') != 'file' or not name.endswith('.md'):
            continue
        path = str(item.get('path') or f'{directory}/{name}')
        file = get_file(path)
        if not file:
            continue
        meta = parse_markdown(file['text'], name[:-3])
        slug = str(meta.get('slug') or name[:-3]).strip().lower()
        if len(slug) > 80 or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', slug):
            continue
        body = (meta.get('body') or '')[:30000]
        title = str(meta.get('title') or '').strip()
        if not title:
            for line in body.splitlines():
                if line.startswith('# '):
                    title = line[2:].strip()
                    break
        if not title:
            continue
        published_at = None
        raw = str(meta.get('published_at') or '').strip()
        if raw:
            try:
                published_at = parse_datetime(raw)
            except ValueError:
                published_at = None
        if published_at and timezone.is_naive(published_at):
            published_at = timezone.make_aware(published_at)
        summary = str(meta.get('summary') or '').strip()[:300]
        BlogPost.objects.update_or_create(slug=slug, defaults={
            'title': title[:160], 'summary': summary, 'body': body,
            'published_at': published_at,
        })
        count += 1
    return count


def read_asset(path):
    """Return bytes for ``blog/<slug>/<file>`` from disk or GitHub, else None."""
    if not is_safe_asset_path(path):
        return None
    local = settings.BASE_DIR / 'static' / path
    if local.is_file():
        return local.read_bytes(), str(local)
    cached = _cache_path(path)
    if cached.is_file():
        return cached.read_bytes(), str(cached)
    if not configured():
        return None
    item = get_file('static/' + path)
    if not item:
        return None
    try:
        cached.write_bytes(item['data'])
    except OSError:
        pass
    return item['data'], 'github'
