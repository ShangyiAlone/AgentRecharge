import base64
import getpass
import re
import secrets
from urllib.parse import quote

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from recharge.models import OperatorSecurity
from recharge.security import encrypt


class Command(BaseCommand):
    help = 'Interactively create an operator and provision mandatory TOTP. Run in a private terminal.'

    def handle(self, *args, **options):
        username = input('管理员用户名（3–32 位英文、数字、_.-）: ').strip().lower()
        if not re.fullmatch(r'[a-z0-9_.-]{3,32}', username):
            raise CommandError('用户名格式错误')
        if get_user_model().objects.filter(username=username).exists():
            raise CommandError('账号已存在；不会自动提升现有账号权限')
        password = getpass.getpass('密码（至少 12 位）: ')
        if password != getpass.getpass('再次输入密码: '):
            raise CommandError('两次密码不一致')
        user = get_user_model()(username=username, is_staff=True)
        try:
            validate_password(password, user=user)
        except ValidationError as exc:
            raise CommandError('; '.join(exc.messages))
        secret = base64.b32encode(secrets.token_bytes(20)).decode()
        with transaction.atomic():
            user.set_password(password)
            user.save()
            OperatorSecurity.objects.create(user=user, totp_encrypted=encrypt(secret))
        self.stdout.write('请在私密终端将以下密钥录入验证器，勿截图分享：')
        self.stdout.write(secret)
        self.stdout.write(f'otpauth://totp/AgentRecharge:{quote(username)}?secret={secret}&issuer=AgentRecharge')
        self.stdout.write(self.style.SUCCESS('管理员已创建。登录必须同时提供密码和动态验证码。'))
