import hashlib
import os
import re
import time
import uuid
from functools import wraps

from django import forms
from django.conf import settings
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from . import github_blog
from .models import BlogImage, BlogPost
from .services import audit

MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_TYPES = (
    (b'\x89PNG\r\n\x1a\n', 'image/png', 'png'),
    (b'\xff\xd8\xff', 'image/jpeg', 'jpg'),
    (b'GIF87a', 'image/gif', 'gif'),
    (b'GIF89a', 'image/gif', 'gif'),
)
IMAGE_REFERENCE = re.compile(r'!\[[^\]]*\]\(([^)\s]+)[^)]*\)|\[[^\]]*\]\(([^)\s]+)[^)]*\)')
SLUG_RE = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')


class BlogPostForm(forms.ModelForm):
    class Meta:
        model = BlogPost
        fields = ('title', 'summary', 'slug', 'body')
        labels = {'title': '标题', 'summary': '摘要（选填）', 'slug': '仓库文件名（英文短名，选填）',
                  'body': '正文'}
        widgets = {'body': forms.Textarea(attrs={'rows': 18}),
                   'slug': forms.TextInput(attrs={'placeholder': '例如 dito-esim，留空自动生成'}),
                   'summary': forms.TextInput(attrs={'maxlength': 300})}


def normalize_slug(value):
    slug = str(value or '').strip().lower()
    if not slug:
        return f'post-{uuid.uuid4().hex[:10]}'
    if len(slug) > 80 or not SLUG_RE.fullmatch(slug):
        raise ValueError('仓库短名只能使用小写英文、数字和短横线。')
    return slug


def operator_page(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        user = request.user
        mfa_at = request.session.get('operator_mfa_at', 0)
        if not (user.is_authenticated and user.is_active and user.is_staff
                and 0 <= time.time() - mfa_at <= settings.OPERATOR_SESSION_SECONDS):
            response = redirect('/admin')
        else:
            response = view(request, *args, **kwargs)
        response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
        return response
    return wrapped


def operator_api(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        user = request.user
        mfa_at = request.session.get('operator_mfa_at', 0)
        if not (user.is_authenticated and user.is_active and user.is_staff
                and 0 <= time.time() - mfa_at <= settings.OPERATOR_SESSION_SECONDS):
            return JsonResponse({'error': '管理员验证已过期，请重新登录。'}, status=401)
        response = view(request, *args, **kwargs)
        response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
        return response
    return wrapped


def sniff_image(head):
    for signature, content_type, extension in IMAGE_TYPES:
        if head.startswith(signature):
            return content_type, extension
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return 'image/webp', 'webp'
    return None, None


def safe_filename(value):
    # Keep the header latin-1 safe; the database filename never controls storage paths.
    name = os.path.basename(str(value or 'image'))[:120]
    name = re.sub(r'[^A-Za-z0-9._-]', '_', name).strip('._') or 'image'
    return name


def remove_image_reference(body, url):
    """Drop markdown image/link nodes that point at a deleted upload."""
    pattern = re.compile(r'!\[[^\]]*\]\(' + re.escape(url) + r'(?:\s+"[^"]*")?\)'
                         r'|\[[^\]]*\]\(' + re.escape(url) + r'\)')
    cleaned = pattern.sub('', body or '')
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned)
    return cleaned.strip()


def adopt_images(post):
    """Attach uploads made before the post was first saved."""
    for image in BlogImage.objects.filter(post__isnull=True):
        if f'/blog/images/{image.pk}' in (post.body or ''):
            image.post = post
            image.save(update_fields=['post'])


def published_posts():
    return BlogPost.objects.filter(published_at__lte=timezone.now()).order_by('-published_at', '-pk')


@require_safe
def index(request):
    posts = published_posts().defer('body')
    page = Paginator(posts, 12).get_page(request.GET.get('page'))
    return render(request, 'blog/index.html', {'page': page})


@require_safe
def detail(request, pk):
    return render(request, 'blog/detail.html', {'post': get_object_or_404(published_posts(), pk=pk)})


@require_safe
def image(request, pk):
    entry = get_object_or_404(BlogImage, pk=pk)
    response = HttpResponse(bytes(entry.data), content_type=entry.content_type)
    response['Cache-Control'] = 'public, max-age=31536000, immutable'
    response['ETag'] = f'"{entry.sha256}"'
    response['X-Content-Type-Options'] = 'nosniff'
    response['Content-Disposition'] = f'inline; filename="{safe_filename(entry.filename)}"'
    return response


@require_safe
def asset(request, path):
    """Serve blog images from the repo/disk, falling back to GitHub in production."""
    found = github_blog.read_asset(path)
    if not found:
        raise Http404
    data, _source = found
    response = HttpResponse(data, content_type=github_blog.content_type(path))
    response['Cache-Control'] = 'public, max-age=3600'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@require_safe
@operator_page
def manage(request):
    posts = BlogPost.objects.defer('body').order_by('-updated_at', '-pk')
    page = Paginator(posts, 20).get_page(request.GET.get('page'))
    return render(request, 'blog/manage.html', {
        'page': page,
        'github_enabled': github_blog.configured(),
        'github_repo': settings.GITHUB_BLOG_REPO,
        'github_branch': settings.GITHUB_BLOG_BRANCH,
        'sync_status': request.GET.get('sync', ''),
    })


@require_POST
@operator_page
def sync(request):
    if not github_blog.configured():
        return redirect(reverse('blog-admin') + '?sync=disabled')
    try:
        count = github_blog.pull_posts()
    except github_blog.GitHubError:
        return redirect(reverse('blog-admin') + '?sync=error')
    audit(request.user, 'blog.synced', None, count=count)
    return redirect(reverse('blog-admin') + f'?sync=ok&count={count}')


@require_http_methods(['GET', 'POST'])
@operator_page
def edit(request, pk=None):
    if request.method == 'GET':
        post = get_object_or_404(BlogPost, pk=pk) if pk else None
        form = BlogPostForm(instance=post)
    else:
        with transaction.atomic():
            post = get_object_or_404(BlogPost.objects.select_for_update(), pk=pk) if pk else None
            form = BlogPostForm(request.POST, instance=post)
            action = request.POST.get('action')
            if form.is_valid():
                will_be_public = action == 'publish' or (action == 'save' and form.instance.published_at)
                if action not in ('save', 'publish', 'unpublish'):
                    form.add_error(None, '请选择有效的保存操作。')
                elif will_be_public and not form.cleaned_data['body']:
                    form.add_error('body', '发布文章需要填写正文。')
                else:
                    try:
                        slug = normalize_slug(form.cleaned_data.get('slug'))
                    except ValueError as exc:
                        form.add_error('slug', str(exc))
                    else:
                        conflicting = BlogPost.objects.filter(slug=slug)
                        if post is not None:
                            conflicting = conflicting.exclude(pk=post.pk)
                        if conflicting.exists():
                            form.add_error('slug', '这个仓库短名已被其他文章使用。')
                        else:
                            entry = form.save(commit=False)
                            entry.slug = slug
                            if action == 'publish' and not entry.published_at:
                                entry.published_at = timezone.now()
                            elif action == 'unpublish':
                                entry.published_at = None
                            old_slug = post.slug if post else ''
                            if github_blog.configured():
                                try:
                                    github_blog.put_post(entry, message=f'blog: {action} {slug}')
                                    if old_slug and old_slug != slug:
                                        github_blog.delete_file(
                                            github_blog.markdown_path(old_slug),
                                            f'blog: rename {old_slug} -> {slug}')
                                except github_blog.GitHubError as exc:
                                    form.add_error(None, f'GitHub 提交失败：{exc}')
                            if not form.errors:
                                entry.save()
                                adopt_images(entry)
                                audit(request.user, f'blog.{action}', entry, slug=slug)
                                return redirect('blog-admin')
    images = list(post.images.order_by('-created_at')) if post else []
    return render(request, 'blog/edit.html', {
        'form': form, 'post': post, 'images': images,
        'github_enabled': github_blog.configured(),
        'github_repo': settings.GITHUB_BLOG_REPO,
        'github_branch': settings.GITHUB_BLOG_BRANCH,
    })


@require_POST
@operator_api
def upload_image(request):
    upload = request.FILES.get('image')
    if upload is None:
        return JsonResponse({'error': '请选择图片文件。'}, status=400)
    if upload.size > MAX_IMAGE_BYTES:
        return JsonResponse({'error': '图片不能超过 5MB。'}, status=413)
    data = upload.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        return JsonResponse({'error': '图片不能超过 5MB。'}, status=413)
    content_type, extension = sniff_image(data[:16])
    if not content_type:
        return JsonResponse({'error': '只支持 PNG、JPEG、GIF 或 WebP 图片。'}, status=400)
    post = None
    post_id = request.POST.get('post_id')
    if post_id:
        post = BlogPost.objects.filter(pk=post_id).first()

    if github_blog.configured():
        if post is None:
            return JsonResponse({'error': '请先保存草稿，再上传图片。'}, status=400)
        filename = safe_filename(upload.name)
        stem = filename.rsplit('.', 1)[0][:50].strip('._') or 'image'
        filename = f'{stem}-{hashlib.sha256(data).hexdigest()[:8]}.{extension}'
        try:
            repo_path = github_blog.put_image(post, filename, data)
        except github_blog.GitHubError as exc:
            return JsonResponse({'error': f'GitHub 上传失败：{exc}'}, status=502)
        audit(request.user, 'blog.image_uploaded', post, path=repo_path, size=len(data),
              content_type=content_type)
        return JsonResponse({'url': github_blog.asset_url(repo_path), 'filename': filename,
                             'size': len(data), 'repo_path': repo_path})

    # 本地未配置 GitHub 时保留数据库上传，便于开发和测试。
    filename = safe_filename(upload.name)
    if '.' not in filename:
        filename = f'{filename}.{extension}'
    entry = BlogImage.objects.create(
        post=post, filename=filename, content_type=content_type, size=len(data),
        sha256=hashlib.sha256(data).hexdigest(), data=data, created_by=request.user,
    )
    audit(request.user, 'blog.image_uploaded', entry, post=str(post.pk) if post else '',
          size=len(data), content_type=content_type)
    return JsonResponse({'id': str(entry.pk), 'url': reverse('blog-image', args=[entry.pk]),
                         'filename': filename, 'size': len(data)})


@require_POST
@operator_api
def delete_image(request, pk):
    entry = get_object_or_404(BlogImage.objects.select_related('post'), pk=pk)
    post = entry.post
    if post is not None:
        url = reverse('blog-image', args=[entry.pk])
        body = remove_image_reference(post.body, url)
        if body != post.body:
            post.body = body
            post.save(update_fields=['body', 'updated_at'])
    audit(request.user, 'blog.image_deleted', entry, post=str(post.pk) if post else '',
          filename=entry.filename)
    entry.delete()
    return JsonResponse({'ok': True})


@require_POST
@operator_api
def delete_repo_image(request):
    """Delete a repository image and remove its Markdown reference."""
    post = get_object_or_404(BlogPost, pk=request.POST.get('post_id'))
    url = str(request.POST.get('url') or '')
    if url.startswith('/static/'):
        repo_path = url[1:]
    elif url.startswith('/blog/asset/'):
        repo_path = 'static/' + url[len('/blog/asset/'):]
    else:
        return JsonResponse({'error': '图片地址无效。'}, status=400)
    static_dir = settings.GITHUB_BLOG_STATIC_DIR.strip('/') + '/'
    if not repo_path.startswith(static_dir) or '..' in repo_path:
        return JsonResponse({'error': '图片地址无效。'}, status=400)
    if github_blog.configured():
        try:
            github_blog.delete_image(repo_path, post.slug)
        except github_blog.GitHubError as exc:
            return JsonResponse({'error': f'GitHub 删除失败：{exc}'}, status=502)
    body = remove_image_reference(post.body, url)
    post.body = body
    post.save(update_fields=['body', 'updated_at'])
    if github_blog.configured():
        try:
            github_blog.put_post(post, message=f'blog: remove image {post.slug}')
        except github_blog.GitHubError as exc:
            return JsonResponse({'error': f'图片已删除，但正文提交 GitHub 失败：{exc}'}, status=502)
    audit(request.user, 'blog.image_deleted', post, path=repo_path)
    return JsonResponse({'ok': True, 'body': body})


@require_POST
@operator_api
def remove_static_reference(request):
    """Old /static/blog/ images are code assets; production images are read-only."""
    post = get_object_or_404(BlogPost, pk=request.POST.get('post_id'))
    url = str(request.POST.get('url') or '')
    if not re.fullmatch(r'/static/blog/[A-Za-z0-9._/\-]{1,200}', url):
        return JsonResponse({'error': '图片地址无效。'}, status=400)
    body = remove_image_reference(post.body, url)
    post.body = body
    post.save(update_fields=['body', 'updated_at'])
    audit(request.user, 'blog.static_image_unlinked', post, url=url)
    return JsonResponse({'ok': True})
