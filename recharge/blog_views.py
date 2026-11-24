import time
from functools import wraps

from django import forms
from django.conf import settings
from django.core.paginator import Paginator
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_safe

from .models import BlogPost
from .services import audit


class BlogPostForm(forms.ModelForm):
    class Meta:
        model = BlogPost
        fields = ('title', 'summary', 'body')
        labels = {'title': '标题', 'summary': '摘要（选填）', 'body': '正文'}
        widgets = {'body': forms.Textarea(attrs={'rows': 18})}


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
@operator_page
def manage(request):
    posts = BlogPost.objects.defer('body').order_by('-updated_at', '-pk')
    page = Paginator(posts, 20).get_page(request.GET.get('page'))
    return render(request, 'blog/manage.html', {'page': page})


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
                    entry = form.save(commit=False)
                    if action == 'publish' and not entry.published_at:
                        entry.published_at = timezone.now()
                    elif action == 'unpublish':
                        entry.published_at = None
                    entry.save()
                    audit(request.user, f'blog.{action}', entry)
                    return redirect('blog-admin')
    return render(request, 'blog/edit.html', {'form': form, 'post': post})
