import base64
import hashlib
import hmac
import re
import struct
import time
from datetime import timedelta

from cryptography.fernet import Fernet
from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import OperatorSecurity, RateBucket


class Problem(Exception):
    def __init__(self, message, status=400):
        self.message = message
        self.status = status


def digest(value):
    return hmac.new(settings.VOUCHER_PEPPER.encode(), value.encode(), hashlib.sha256).hexdigest()


def encrypt(value):
    return Fernet(settings.DATA_KEY.encode()).encrypt(value.encode()).decode()


def decrypt(value):
    return Fernet(settings.DATA_KEY.encode()).decrypt(value.encode()).decode()


def throttle(scope, identity, limit, seconds):
    now = timezone.now()
    window = int(now.timestamp()) // seconds
    key = digest(f'rate:{scope}:{identity}:{window}')
    with transaction.atomic():
        bucket, _ = RateBucket.objects.get_or_create(
            key=key, defaults={'expires_at': now + timedelta(seconds=seconds * 2)})
        if not RateBucket.objects.filter(pk=key, count__lt=limit).update(count=F('count') + 1):
            raise Problem('操作过于频繁，请稍后再试。', 429)


def totp_code(secret, counter):
    raw = base64.b32decode(secret)
    value = hmac.new(raw, struct.pack('>Q', counter), hashlib.sha1).digest()
    offset = value[-1] & 15
    return f'{(struct.unpack(">I", value[offset:offset + 4])[0] & 0x7fffffff) % 1000000:06d}'


def verify_totp(user, code):
    if not isinstance(code, str) or not re.fullmatch(r'\d{6}', code):
        return False
    with transaction.atomic():
        try:
            profile = OperatorSecurity.objects.select_for_update().get(user=user)
        except OperatorSecurity.DoesNotExist:
            return False
        counter = int(time.time()) // 30
        secret = decrypt(profile.totp_encrypted)
        for candidate in (counter, counter - 1, counter + 1):
            if candidate > profile.last_counter and hmac.compare_digest(totp_code(secret, candidate), code):
                return bool(OperatorSecurity.objects.filter(user=user, last_counter__lt=candidate)
                            .update(last_counter=candidate))
    return False


def text_field(data, key, minimum=1, maximum=120):
    value = data.get(key)
    # A minimum of zero or below marks the field as optional: a missing key is an empty string.
    if value is None and minimum <= 0:
        return ''
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        raise Problem(f'{key} 格式或长度不正确。')
    value = value.strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise Problem('输入包含不允许的控制字符。')
    return value


def cents_field(data, key, maximum=None, zero=False):
    value = data.get(key)
    if type(value) is not int or not (0 if zero else 1) <= value <= (maximum or settings.MAX_ORDER_CENTS):
        raise Problem('金额必须使用整数分，且不得超过单笔限额。')
    return value


def password_field(data, minimum=1):
    # Passwords are never trimmed or otherwise normalized.
    value = data.get('password')
    if not isinstance(value, str) or not minimum <= len(value) <= 128:
        raise Problem('密码长度不正确。')
    return value
