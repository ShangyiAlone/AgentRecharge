"""Import the owner's requested first article without duplicating or overwriting it."""
import uuid

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from recharge.models import BlogPost
from recharge.services import audit

SOURCE = 'https://x.com/xiao_yi__/status/2124939725500985509'
POST_ID = uuid.uuid5(uuid.NAMESPACE_URL, SOURCE)


class Command(BaseCommand):
    help = 'Import the owner-approved DITO tutorial. Add --publish to make it public.'

    def add_arguments(self, parser):
        parser.add_argument('--publish', action='store_true')

    def handle(self, *args, **options):
        with transaction.atomic():
            post, created = BlogPost.objects.get_or_create(pk=POST_ID, defaults={
                'title': '不出国，如何拥有一个海外手机号？',
                'summary': 'xy晓宜的 DITO eSIM 实测记录：购买、EasyEUICC 白卡写入、真实身份登记与保号说明。',
                'body': (settings.BASE_DIR / 'content/blog/dito-esim.md').read_text(encoding='utf-8'),
            })
            if created:
                audit(None, 'blog.imported', post, source=SOURCE)
            if options['publish'] and not post.published_at:
                post.published_at = timezone.now()
                post.save(update_fields=['published_at', 'updated_at'])
                audit(None, 'blog.publish', post)
        self.stdout.write(f'{"已发布" if post.published_at else "已保存草稿"}：{post.title}\n/blog/{post.pk}/')
