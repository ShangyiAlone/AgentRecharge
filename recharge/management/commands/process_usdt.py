import logging
import time

from django.core.management.base import BaseCommand
from django.db import OperationalError, close_old_connections
from django.utils import timezone

from recharge.usdt import check_due_payments, networks, send_due_mail

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = 'Verify queued USDT transfers and deliver paid orders.'

    def add_arguments(self, parser):
        parser.add_argument('--once', action='store_true')

    def handle(self, *args, **options):
        while True:
            close_old_connections()
            if networks():
                try:
                    send_due_mail(timezone.now())
                    check_due_payments(timezone.now())
                except OperationalError:
                    logger.warning('USDT worker database connection unavailable')
            if options['once']:
                return
            time.sleep(10)
