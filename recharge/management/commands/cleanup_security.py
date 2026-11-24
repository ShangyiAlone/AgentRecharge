from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone
from recharge.models import BrowserLaunch, Order, RateBucket, RedemptionOrder, USDTCheckout
from recharge.usdt import CHECK_PERIOD, release_expired_stock


class Command(BaseCommand):
    help = 'Delete expired rate-limit buckets and stale user session vouchers; run daily alongside Django clearsessions.'

    def handle(self, *args, **options):
        release_expired_stock(timezone.now())
        count, _ = RateBucket.objects.filter(expires_at__lt=timezone.now()).delete()
        self.stdout.write(f'Deleted {count} expired buckets.')
        # Historical workflow no longer exposes session exports. Bound retention there too.
        wiped = Order.objects.filter(session_encrypted__gt='',
            updated_at__lt=timezone.now()-timedelta(hours=6)).update(session_encrypted='')
        self.stdout.write(f'Wiped sessions on {wiped} stale legacy orders.')
        expired = RedemptionOrder.objects.filter(session_encrypted__gt='',
            credential_expires_at__lte=timezone.now()).update(session_encrypted='')
        BrowserLaunch.objects.filter(status__in=['pending', 'claimed'], expires_at__lte=timezone.now()).update(status='expired')
        self.stdout.write(f'Wiped {expired} expired redemption sessions.')
        USDTCheckout.objects.filter(txid__isnull=True, expires_at__lt=timezone.now() - CHECK_PERIOD).exclude(
            email_encrypted=''
        ).update(email_encrypted='', shipping_encrypted='', check_at=None, candidate_txid='')
