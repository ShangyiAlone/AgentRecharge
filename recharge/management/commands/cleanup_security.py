from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone
from recharge.models import Order, RateBucket


class Command(BaseCommand):
    help = 'Delete expired rate-limit buckets and stale user session vouchers; run daily alongside Django clearsessions.'

    def handle(self, *args, **options):
        count, _ = RateBucket.objects.filter(expires_at__lt=timezone.now()).delete()
        self.stdout.write(f'Deleted {count} expired buckets.')
        # 兜底清理：已终态订单的会话凭证在流转时即被擦除，这里按updated_at延迟一天再清一次，
        # 防止任何旁路写入残留。
        wiped = Order.objects.filter(session_encrypted__gt='',
                                     status__in=[Order.State.SUCCEEDED, Order.State.REFUNDED],
                                     updated_at__lt=timezone.now() - timedelta(hours=24)
                                     ).update(session_encrypted='')
        self.stdout.write(f'Wiped sessions on {wiped} settled orders.')
