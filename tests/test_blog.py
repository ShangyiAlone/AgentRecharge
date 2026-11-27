import base64
import time
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from recharge import github_blog
from recharge.models import BlogImage, BlogPost
from recharge.templatetags.blog_markdown import blog_markdown


class BlogMarkdownTests(SimpleTestCase):
    def test_markdown_renders_tutorial_images_headings_and_links(self):
        result = blog_markdown('## 安装步骤\n\n1. 下载应用\n2. 扫描订单二维码\n\n'
                               '![步骤图](/static/blog/dito-esim/install.png)\n\n'
                               '[官方说明](https://dito.ph/esim)')
        self.assertIn('<h2>安装步骤</h2>', result)
        self.assertIn('<ol>', result)
        self.assertIn('src="/static/blog/dito-esim/install.png"', result)
        self.assertIn('href="https://dito.ph/esim"', result)

    def test_raw_html_and_dangerous_link_schemes_cannot_execute(self):
        result = blog_markdown('<script>alert(1)</script>\n<img src=x onerror=alert(1)>\n\n'
                               '[click](javascript:alert(1))\n\n![image](data:image/svg+xml,evil)')
        self.assertNotIn('<script>', result)
        self.assertNotIn('<img src=x', result)
        self.assertNotIn('href="javascript:', result)
        self.assertNotIn('src="data:image/svg+xml', result)
        self.assertIn('&lt;script&gt;', result)


class BlogTests(TestCase):
    def test_import_is_idempotent_and_does_not_overwrite_authored_changes(self):
        call_command('publish_dito_article', stdout=StringIO())
        post = BlogPost.objects.get()
        self.assertIsNone(post.published_at)
        self.assertIn('https://x.com/xiao_yi__/status/2124939725500985509', post.body)
        post.body = '作者后续修改'
        post.save()
        call_command('publish_dito_article', publish=True, stdout=StringIO())
        call_command('publish_dito_article', publish=True, stdout=StringIO())
        self.assertEqual(BlogPost.objects.count(), 1)
        post.refresh_from_db()
        self.assertIsNotNone(post.published_at)
        self.assertEqual(post.body, '作者后续修改')

    def test_only_operator_with_fresh_mfa_can_create_posts(self):
        url = reverse('blog-create')
        data = {'title': '私人草稿', 'action': 'save'}
        self.assertRedirects(self.client.post(url, data), '/admin', fetch_redirect_response=False)

        operator = get_user_model().objects.create_user('blog-operator', is_staff=True)
        self.client.force_login(operator)
        self.assertRedirects(self.client.get(url), '/admin', fetch_redirect_response=False)

        session = self.client.session
        session['operator_mfa_at'] = time.time()
        session.save()
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.cookies = self.client.cookies
        self.assertEqual(csrf_client.post(url, data).status_code, 403)
        self.assertFalse(BlogPost.objects.exists())

    def test_publish_and_withdraw_control_public_visibility(self):
        operator = get_user_model().objects.create_user('blog-author', is_staff=True)
        self.client.force_login(operator)
        session = self.client.session
        session['operator_mfa_at'] = time.time()
        session.save()

        create = reverse('blog-create')
        data = {'title': '我的第一篇文章', 'summary': '文章摘要', 'body': '<script>alert(1)</script>'}
        self.assertContains(self.client.post(create, {**data, 'body': '', 'action': 'publish'}),
                            '发布文章需要填写正文。')
        self.assertRedirects(self.client.post(create, {**data, 'action': 'save'}), reverse('blog-admin'))
        post = BlogPost.objects.get()
        public = Client()
        index = reverse('blog')
        detail = reverse('blog-detail', args=[post.pk])
        edit = reverse('blog-edit', args=[post.pk])
        self.assertNotContains(public.get(index), data['title'])
        self.assertEqual(public.get(detail).status_code, 404)

        self.assertRedirects(self.client.post(edit, {**data, 'action': 'publish'}), reverse('blog-admin'))
        self.assertContains(public.get(index), data['title'])
        response = public.get(detail)
        self.assertContains(response, '&lt;script&gt;alert(1)&lt;/script&gt;')
        self.assertNotContains(response, data['body'])

        self.assertRedirects(self.client.post(edit, {**data, 'action': 'unpublish'}), reverse('blog-admin'))
        self.assertNotContains(public.get(index), data['title'])
        self.assertEqual(public.get(detail).status_code, 404)

    def test_operator_can_upload_attach_and_delete_a_post_image(self):
        import base64
        from django.core.files.uploadedfile import SimpleUploadedFile

        operator = get_user_model().objects.create_user('blog-image-author', is_staff=True)
        self.client.force_login(operator)
        session = self.client.session
        session['operator_mfa_at'] = time.time()
        session.save()
        png = base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9ZQmcAAAAASUVORK5CYII=')
        upload = self.client.post(reverse('blog-image-upload'), {
            'image': SimpleUploadedFile('demo.png', png, content_type='image/png')})
        self.assertEqual(upload.status_code, 200)
        payload = upload.json()
        self.assertTrue(payload['url'].startswith('/blog/images/'))
        url = reverse('blog-create')
        body = f"图片：![demo]({payload['url']})"
        self.assertRedirects(self.client.post(url, {
            'title': '带图片的文章', 'summary': '', 'body': body, 'action': 'publish'}),
            reverse('blog-admin'))
        post = BlogPost.objects.get(title='带图片的文章')
        self.assertEqual(post.images.count(), 1)
        self.assertContains(Client().get(reverse('blog-detail', args=[post.pk])), payload['url'])
        removed = self.client.post(reverse('blog-image-delete', args=[payload['id']]))
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(post.images.count(), 0)
        post.refresh_from_db()
        self.assertNotIn(payload['url'], post.body)


class GitHubMarkdownTests(SimpleTestCase):
    def test_front_matter_round_trip_preserves_fields_and_body(self):
        from django.utils import timezone

        text = github_blog.render_markdown(
            '标题', '摘要', 'hello-world', '## 正文\n\n内容', timezone.now())
        meta = github_blog.parse_markdown(text)
        self.assertEqual(meta['title'], '标题')
        self.assertEqual(meta['summary'], '摘要')
        self.assertEqual(meta['slug'], 'hello-world')
        self.assertTrue(meta['published_at'])
        self.assertEqual(meta['body'], '## 正文\n\n内容')

    def test_local_repo_asset_is_served_without_github(self):
        found = github_blog.read_asset('blog/dito-esim/cover.png')
        self.assertIsNotNone(found)
        data, source = found
        self.assertTrue(data.startswith(b'\x89PNG'))
        self.assertNotEqual(source, 'github')

    def test_unsafe_asset_paths_are_rejected(self):
        self.assertIsNone(github_blog.read_asset('../etc/passwd'))
        self.assertIsNone(github_blog.read_asset('blog/../../etc/passwd'))

    @patch('recharge.github_blog.put_file')
    @patch('recharge.github_blog.get_file')
    def test_uploading_the_same_image_twice_reuses_the_repository_file(self, get_file, put_file):
        get_file.return_value = {'data': b'image-bytes', 'sha': 'abc123'}

        class Post:
            slug = 'same-image'

        path = github_blog.put_image(Post(), 'demo-12345678.png', b'image-bytes')
        self.assertEqual(path, 'static/blog/same-image/demo-12345678.png')
        put_file.assert_not_called()


class BlogAssetRouteTests(TestCase):
    def test_repository_asset_is_served_over_http(self):
        response = self.client.get('/blog/asset/blog/dito-esim/cover.png')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/png')
        self.assertTrue(response.content.startswith(b'\x89PNG'))

    def test_unknown_asset_is_not_found(self):
        self.assertEqual(
            self.client.get('/blog/asset/blog/dito-esim/missing.png').status_code, 404)
        self.assertEqual(self.client.get('/blog/asset/../etc/passwd').status_code, 404)


@override_settings(
    GITHUB_BLOG_REPO='owner/repo', GITHUB_BLOG_TOKEN='test-token',
    GITHUB_BLOG_BRANCH='main')
class GitHubBlogEditorTests(TestCase):
    def setUp(self):
        self.operator = get_user_model().objects.create_user(
            'github-author', is_staff=True)
        self.client.force_login(self.operator)
        session = self.client.session
        session['operator_mfa_at'] = time.time()
        session.save()

    def test_editor_commits_markdown_to_repository(self):
        with patch('recharge.blog_views.github_blog.put_post') as put_post:
            response = self.client.post(reverse('blog-create'), {
                'title': 'GitHub 文章', 'summary': '摘要', 'slug': 'github-post',
                'body': '## 正文', 'action': 'publish',
            })
        self.assertRedirects(response, reverse('blog-admin'))
        post = BlogPost.objects.get(slug='github-post')
        self.assertIsNotNone(post.published_at)
        put_post.assert_called_once()
        self.assertEqual(put_post.call_args.args[0].slug, 'github-post')

    def test_repository_failure_does_not_save_a_local_copy(self):
        with patch('recharge.blog_views.github_blog.put_post',
                   side_effect=github_blog.GitHubError('token 失效')) as put_post:
            response = self.client.post(reverse('blog-create'), {
                'title': '失败文章', 'summary': '', 'slug': 'failed-post',
                'body': '正文', 'action': 'save',
            })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'GitHub 提交失败')
        put_post.assert_called_once()
        self.assertFalse(BlogPost.objects.filter(slug='failed-post').exists())

    def test_image_upload_commits_to_repo_instead_of_database(self):
        post = BlogPost.objects.create(slug='image-post', title='图片文章', body='')
        png = base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9ZQmcAAAAASUVORK5CYII=')
        with patch('recharge.blog_views.github_blog.put_image',
                   return_value='static/blog/image-post/demo-12345678.png') as put_image:
            response = self.client.post(reverse('blog-image-upload'), {
                'post_id': str(post.pk),
                'image': SimpleUploadedFile('demo.png', png, content_type='image/png'),
            })
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertEqual(payload['url'], '/blog/asset/blog/image-post/demo-12345678.png')
        self.assertIn('repo_path', payload)
        put_image.assert_called_once()
        self.assertFalse(BlogImage.objects.exists())

    def test_push_command_does_not_require_a_created_at_column(self):
        BlogPost.objects.create(slug='push-me', title='推送文章', body='正文')
        with patch('recharge.github_blog.put_post') as put_post:
            call_command('sync_blog', '--push', stdout=StringIO())
        put_post.assert_called_once()

    def test_deleting_repo_image_removes_file_and_markdown_reference(self):
        url = '/static/blog/image-post/old.png'
        post = BlogPost.objects.create(slug='image-post', title='图片文章',
                                       body=f'前文\n\n![旧图]({url})\n\n后文')
        with patch('recharge.blog_views.github_blog.delete_image') as delete_image, \
                patch('recharge.blog_views.github_blog.put_post') as put_post:
            response = self.client.post(reverse('blog-repo-image-delete'), {
                'post_id': str(post.pk), 'url': url})
        self.assertEqual(response.status_code, 200, response.content)
        post.refresh_from_db()
        self.assertNotIn(url, post.body)
        self.assertIn('后文', post.body)
        delete_image.assert_called_once_with('static/blog/image-post/old.png', 'image-post')
        put_post.assert_called_once()
