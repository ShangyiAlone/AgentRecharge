"""Print newly generated deployment secrets in the user's private terminal only."""
import secrets
from cryptography.fernet import Fernet

if __name__ == '__main__':
    print('请在私密终端操作，将以下值填入服务器 .env，勿分享或提交到 Git。')
    print('SECRET_KEY=' + secrets.token_urlsafe(64))
    print('DATA_KEY=' + Fernet.generate_key().decode())
    print('VOUCHER_PEPPER=' + secrets.token_urlsafe(64))
    print('POSTGRES_PASSWORD=' + secrets.token_hex(32))
    print('DATABASE_APP_PASSWORD=' + secrets.token_hex(32))
