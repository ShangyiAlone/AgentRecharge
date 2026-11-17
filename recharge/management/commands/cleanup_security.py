from django.core.management.base import BaseCommand
from django.utils import timezone
from recharge.models import RateBucket


class Command(BaseCommand):
    help = 'Delete expired rate-limit buckets; run daily alongside Django clearsessions.'

    def handle(self, *args, **options):
        count, _ = RateBucket.objects.filter(expires_at__lt=timezone.now()).delete()
        self.stdout.write(f'Deleted {count} expired buckets.')
