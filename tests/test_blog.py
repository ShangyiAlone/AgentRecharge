import time
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse

from recharge.models import BlogPost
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
