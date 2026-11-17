from django.core.management.base import BaseCommand
from recharge.models import Product


class Command(BaseCommand):
    help = 'Create missing GPT/Claude drafts without inventing prices or changing existing plans.'

    def handle(self, *args, **options):
        count = 0
        for platform in ('GPT', 'Claude'):
            if Product.objects.filter(platform=platform).exists():
                continue
            Product.objects.create(name=f'{platform} 充值服务', platform=platform, sale_cents=None, active=False,
                                   description='请先确认可用方案、人民币价格与人工开通方式，再上架。',
                                   target_label='充值账户 ID / 邮箱',
                                   target_help='仅用于核对账户。请勿填写密码、Cookie 或 Token。')
            count += 1
        self.stdout.write(f'已补充 {count} 个 GPT / Claude 草稿；配置真实方案与售价后再上架。')
