import time

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from recharge.models import BlogPost


class BlogTests(TestCase):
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
