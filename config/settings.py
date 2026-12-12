import json
import ipaddress
import os
from pathlib import Path
from urllib.parse import urlsplit

import dj_database_url
from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured
from django.utils.crypto import get_random_string

BASE_DIR = Path(__file__).resolve().parent.parent
PRODUCTION = os.environ.get('APP_ENV') == 'production'
DEBUG = False  # Errors never expose settings or customer data, including locally.

local = {}
if not PRODUCTION:
    path = BASE_DIR / '.local-secrets.json'
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, 'w') as stream:
            json.dump({'SECRET_KEY': get_random_string(64),
                       'DATA_KEY': Fernet.generate_key().decode(),
                       'VOUCHER_PEPPER': get_random_string(64)}, stream)
    local = json.loads(path.read_text())

def secret(name):
    value = os.environ.get(name) or local.get(name)
    if not value:
        raise ImproperlyConfigured(f'{name} is required')
    return value

SECRET_KEY = secret('SECRET_KEY')
DATA_KEY = secret('DATA_KEY')
VOUCHER_PEPPER = secret('VOUCHER_PEPPER')
Fernet(DATA_KEY.encode())  # Fail at startup on invalid keys.
if len(SECRET_KEY) < 50 or len(VOUCHER_PEPPER) < 50:
    raise ImproperlyConfigured('SECRET_KEY and VOUCHER_PEPPER must have >= 50 characters')
APP_ORIGIN = os.environ.get('APP_ORIGIN', 'http://localhost:8000').rstrip('/')
origin = urlsplit(APP_ORIGIN)
if origin.scheme not in ('http', 'https') or not origin.netloc or origin.path or origin.query or origin.fragment or origin.username or origin.password:
    raise ImproperlyConfigured('APP_ORIGIN must be an absolute origin without path or credentials')
if PRODUCTION and origin.scheme != 'https':
    raise ImproperlyConfigured('Production requires an HTTPS APP_ORIGIN')
ALLOWED_HOSTS = [origin.hostname] if PRODUCTION else ['localhost', '127.0.0.1', '[::1]', 'testserver']
CSRF_TRUSTED_ORIGINS = [APP_ORIGIN]
INSTALLED_APPS = ['django.contrib.auth', 'django.contrib.contenttypes',
                  'django.contrib.sessions', 'django.contrib.staticfiles', 'recharge']
MIDDLEWARE = ['django.middleware.security.SecurityMiddleware',
              'whitenoise.middleware.WhiteNoiseMiddleware',
              'django.contrib.sessions.middleware.SessionMiddleware',
              'django.middleware.common.CommonMiddleware',
              'django.middleware.csrf.CsrfViewMiddleware',
              'django.contrib.auth.middleware.AuthenticationMiddleware',
              'django.middleware.clickjacking.XFrameOptionsMiddleware',
              'recharge.middleware.SecurityHeadersMiddleware']
ROOT_URLCONF = 'config.urls'
WSGI_APPLICATION = 'config.wsgi.application'
TEMPLATES = [{'BACKEND': 'django.template.backends.django.DjangoTemplates',
              'DIRS': [BASE_DIR / 'templates'], 'APP_DIRS': True,
              'OPTIONS': {'context_processors': ['django.template.context_processors.request',
                                                 'recharge.context_processors.customer_contacts']}}]
database_url = os.environ.get('DATABASE_URL')
if PRODUCTION and (not database_url or not database_url.startswith(('postgres://', 'postgresql://'))):
    raise ImproperlyConfigured('Production requires PostgreSQL DATABASE_URL')
DATABASES = {'default': dj_database_url.parse(database_url, conn_max_age=60) if database_url else
             {'ENGINE': 'django.db.backends.sqlite3', 'NAME': BASE_DIR / 'db.sqlite3',
              'OPTIONS': {'timeout': 20, 'transaction_mode': 'IMMEDIATE'}}}
PASSWORD_HASHERS = ['django.contrib.auth.hashers.Argon2PasswordHasher',
                    'django.contrib.auth.hashers.PBKDF2PasswordHasher']
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator', 'OPTIONS': {'min_length': 12}},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]
LANGUAGE_CODE = 'zh-hans'
TIME_ZONE = 'Asia/Shanghai'
USE_I18N = True
USE_TZ = True
STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'
STORAGES = {'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage' if PRODUCTION
                           else 'django.contrib.staticfiles.storage.StaticFilesStorage'}}
WHITENOISE_USE_FINDERS = not PRODUCTION
WHITENOISE_AUTOREFRESH = not PRODUCTION
WHITENOISE_MAX_AGE = 60 if PRODUCTION else 0
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Strict'
SESSION_COOKIE_SECURE = PRODUCTION
SESSION_COOKIE_AGE = 8 * 3600
# 管理员（staff）登录后 30 天内免重新登录；登录时 set_expiry 写入的显式过期
# 时间会覆盖「关浏览器即失效」，因此关掉浏览器也不会退出。
# 该值同时是 /admin 的 TOTP 免验证窗口。
ADMIN_SESSION_DAYS = max(1, int(os.environ.get('ADMIN_SESSION_DAYS', '30')))
OPERATOR_SESSION_SECONDS = ADMIN_SESSION_DAYS * 24 * 60 * 60
SESSION_EXPIRE_AT_BROWSER_CLOSE = False
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = 'Strict'
CSRF_COOKIE_SECURE = PRODUCTION
CSRF_FAILURE_VIEW = 'recharge.views.csrf_failure'
SECURE_SSL_REDIRECT = PRODUCTION
SECURE_HSTS_SECONDS = 31536000 if PRODUCTION else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = PRODUCTION
SECURE_HSTS_PRELOAD = PRODUCTION
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = 'same-origin'
X_FRAME_OPTIONS = 'DENY'
if os.environ.get('TRUST_PROXY') == '1':
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
TRUSTED_PROXY_NETWORKS = [ipaddress.ip_network(value.strip()) for value in
                          os.environ.get('TRUSTED_PROXY_CIDRS', '').split(',') if value.strip()]
DATA_UPLOAD_MAX_MEMORY_SIZE = 262144
DATA_UPLOAD_MAX_NUMBER_FIELDS = 20
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
SUPPORT_CONTACT = os.environ.get('SUPPORT_CONTACT', '请通过原购卡渠道联系商家')
# 客服联系方式：默认是示例值，线上通过 CUSTOMER_CONTACTS 环境变量注入真实联系方式。
DEFAULT_CUSTOMER_CONTACTS = [
    {'id': 'wechat', 'label': '微信客服', 'value': 'example_wechat',
     'url': 'https://weixin.qq.com/'},
    {'id': 'qq-group', 'label': 'QQ群', 'value': '123456789',
     'url': 'mqqapi://card/show_pslcard?src_type=internal&version=1&uin=123456789&card_type=group&source=qrcode'},
    {'id': 'qq-person', 'label': '个人 QQ', 'value': '987654321',
     'url': 'https://wpa.qq.com/msgrd?v=3&uin=987654321&site=qq&menu=yes'},
    {'id': 'telegram', 'label': 'Telegram 客服', 'value': '@ExampleSupport',
     'url': 'https://t.me/ExampleSupport'},
    {'id': 'channel', 'label': 'Telegram 频道', 'value': '@ExampleChannel',
     'url': 'https://t.me/ExampleChannel'},
    {'id': 'whatsapp', 'label': 'WhatsApp', 'value': '+1 555 010 0000',
     'url': 'https://wa.me/15550100000'},
]


def load_customer_contacts(raw):
    if not raw:
        return DEFAULT_CUSTOMER_CONTACTS
    try:
        items = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ImproperlyConfigured('CUSTOMER_CONTACTS 必须是合法的 JSON 数组。') from error
    if not isinstance(items, list) or not all(
            isinstance(item, dict)
            and all(isinstance(item.get(key), str) and item[key] for key in ('id', 'label', 'value', 'url'))
            for item in items):
        raise ImproperlyConfigured('CUSTOMER_CONTACTS 每项必须包含 id、label、value、url 字符串。')
    return items


CUSTOMER_CONTACTS = load_customer_contacts(os.environ.get('CUSTOMER_CONTACTS', '').strip())

# 面包多（mbd.pub）国内支付通道：商品名 → 面包多买家页链接。
# 买家在面包多店铺页用 WeChat/Alipay 付款，商家线下代充；线上可用 MBD_PAY_URLS 环境变量（JSON 对象）覆盖。
DEFAULT_MBD_PAY_URLS = {
    'Claude Pro 会员代充': 'https://mbd.pub/o/bread/YZaXlJhpbQ==',
    'Claude Pro 5X 会员代充': 'https://mbd.pub/o/bread/YZaXlJhqZA==',
    'Claude Pro 20X 会员代充': 'https://mbd.pub/o/bread/YZaXlJhqZQ==',
    'ChatGPT Plus 月度充值': 'https://mbd.pub/o/bread/YZaXlJhqZg==',
    'ChatGPT Pro 5X 月度充值': 'https://mbd.pub/o/bread/YZaXlJhqZw==',
    'ChatGPT Pro 20X 月度充值': 'https://mbd.pub/o/bread/YZaXlJhqaA==',
    'ChatGPT Pro 50X 月度充值': 'https://mbd.pub/o/bread/YZaXlJhqaQ==',
    'Gemini Pro 会员代充': 'https://mbd.pub/o/bread/YZaXlJhqag==',
    'Gemini Ultra 5X 会员代充': 'https://mbd.pub/o/bread/YZaXlJhqaw==',
    'Gemini Ultra 20X 会员代充': 'https://mbd.pub/o/bread/YZaXlJhqbA==',
}


def load_mbd_pay_urls(raw):
    if not raw:
        return DEFAULT_MBD_PAY_URLS
    try:
        items = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ImproperlyConfigured('MBD_PAY_URLS 必须是合法的 JSON 对象。') from error
    if not isinstance(items, dict) or not all(
            isinstance(key, str) and key and isinstance(value, str)
            and value.startswith('https://') for key, value in items.items()):
        raise ImproperlyConfigured('MBD_PAY_URLS 必须是「商品名 → https 链接」的 JSON 对象。')
    return items


MBD_PAY_URLS = load_mbd_pay_urls(os.environ.get('MBD_PAY_URLS', '').strip())
MAX_ORDER_CENTS = int(os.environ.get('MAX_ORDER_CENTS', '500000'))
USDT_MODE = os.environ.get('USDT_MODE', '')
USDT_TRON_ADDRESS = os.environ.get('USDT_TRON_ADDRESS', '')
USDT_BSC_ADDRESS = os.environ.get('USDT_BSC_ADDRESS', '')
USDT_BSC_TEST_CONTRACT = os.environ.get('USDT_BSC_TEST_CONTRACT', '')
USDT_ISSUER = os.environ.get('USDT_ISSUER', '')
TRONGRID_API_KEY = os.environ.get('TRONGRID_API_KEY', '')
BSC_RPC_URL = os.environ.get('BSC_RPC_URL', '')
RESEND_API_KEY = os.environ.get('RESEND_API_KEY', '')
USDT_MAIL_FROM = os.environ.get('USDT_MAIL_FROM') or 'AgentRecharge <no-reply@example.com>'
USDT_TEST_EMAIL = os.environ.get('USDT_TEST_EMAIL', '')
DAILY_REDEEM_LIMIT_CENTS = int(os.environ.get('DAILY_REDEEM_LIMIT_CENTS', '1000000'))
DEFAULT_EXCEPTION_REPORTER_FILTER = 'django.views.debug.SafeExceptionReporterFilter'
REDEMPTION_SESSION_HOURS = 6

AGENT_INVITE_DAYS = int(os.environ.get('AGENT_INVITE_DAYS', '14'))
