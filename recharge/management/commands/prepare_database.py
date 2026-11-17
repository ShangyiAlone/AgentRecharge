from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection


class Command(BaseCommand):
    help = 'Run migrations as the owner role and restrict runtime audit permissions (Docker deployment).'

    def handle(self, *args, **options):
        if connection.vendor != 'postgresql':
            raise CommandError('This deployment command requires PostgreSQL.')
        call_command('migrate', interactive=False)
        with connection.cursor() as cursor:
            cursor.execute('REVOKE UPDATE, DELETE, TRUNCATE ON recharge_auditevent FROM recharge_app')
        self.stdout.write('Migrations ready. Runtime role cannot modify or delete audit records.')
