from django.db import migrations


def focus_catalog(apps, schema_editor):
    Product = apps.get_model('recharge', 'Product')
    alias = {'gpt': 'GPT', 'chatgpt': 'GPT', 'openai': 'GPT', 'claude': 'Claude', 'anthropic': 'Claude'}
    for product in Product.objects.all().iterator():
        platform = alias.get(product.platform.strip().lower())
        if platform:
            if product.platform != platform:
                product.platform = platform
                product.save(update_fields=['platform'])
        elif product.active:
            # Retain all historical products and financial records; retire new sales only.
            product.active = False
            product.save(update_fields=['active'])
    for platform in ('GPT', 'Claude'):
        if not Product.objects.filter(platform=platform).exists():
            Product.objects.create(name=f'{platform} 充值服务', platform=platform, active=False, sale_cents=None,
                description='请先确认可用方案、人民币价格与人工开通方式，再上架。',
                target_label='充值账户 ID / 邮箱', target_help='仅用于核对账户。请勿填写密码、Cookie 或 Token。')


class Migration(migrations.Migration):
    dependencies = [('recharge', '0003_remove_product_positive_product_price_and_more')]
    operations = [migrations.RunPython(focus_catalog, migrations.RunPython.noop)]
