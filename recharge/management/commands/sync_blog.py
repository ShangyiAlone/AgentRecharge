from django.core.management.base import BaseCommand, CommandError

from recharge import github_blog
from recharge.models import BlogPost


class Command(BaseCommand):
    help = ('Import content/blog/*.md from the configured GitHub repo into the database, '
            'or push local posts with --push.')

    def add_arguments(self, parser):
        parser.add_argument('--push', action='store_true',
                            help='Push every local post to GitHub instead of pulling.')

    def handle(self, *args, **options):
        if not github_blog.configured():
            raise CommandError('Set GITHUB_BLOG_REPO and GITHUB_BLOG_TOKEN first.')
        if options['push']:
            count = 0
            for post in BlogPost.objects.order_by('updated_at'):
                if not post.slug:
                    self.stderr.write(f'Skipping post without slug: {post.pk}')
                    continue
                github_blog.put_post(post, message=f'blog: initial import {post.slug}')
                count += 1
            self.stdout.write(f'Pushed {count} post(s) to GitHub.')
            return
        count = github_blog.pull_posts()
        self.stdout.write(f'Imported {count} post(s) from GitHub.')
