"""Seed the two approved physical SKUs without resetting live inventory/prices."""
from django.core.management.base import BaseCommand
from recharge.models import Product


HARDWARE = (
    {'id': '1bd5bc72-b299-4ff5-a0aa-dbd6489be210', 'platform': 'eSIM 空白卡',
     'name': '210KB eSIM 空白卡（单卡）', 'sale_cents': None, 'usdt_cents': 990,
     'description': '210KB eUICC 实体空白卡，三切卡型。仅含单卡，不含号码或通信套餐。',
     'details': '包装：210KB eSIM 空白卡 1 张。\n三切卡型：标准 SIM / micro / nano。\n'
                '用于写入兼容的 eSIM 配置文件；配置文件、号码及套餐需另行准备。\n'
                '写入前请确认手机、读卡器及软件兼容性，可保存数量取决于配置文件大小。\n'
                '单卡销售，不含读卡器。包邮，付款确认后 48 小时内发货。'},
    {'id': 'f5177ead-b63d-428b-951c-e5f47cdc0052', 'platform': 'eSIM 读卡器',
     'name': 'Type-C eSIM 读卡器（含 USB 转接头）', 'sale_cents': None, 'usdt_cents': 2500,
     'description': 'Type-C 接口 eSIM/SIM 写卡读卡器，附 USB 转接头，可连接兼容的手机或电脑。',
     'details': '包装：Type-C 读卡器 1 个、USB 转接头 1 个。\n'
                '用于兼容 eUICC 空白卡写入及 eSIM 配置文件下载。\n'
                '使用前请确认设备接口、系统和写卡软件兼容性；支持情况以设备和软件实际能力为准。\n'
                '不含空白卡、号码及通信套餐。包邮，付款确认后 48 小时内发货。'},
)


class Command(BaseCommand):
    help = 'Add eSIM 210KB card (9.9 USDT) and reader (25 USDT), initially 100 units each.'

    def handle(self, *args, **options):
        for item in HARDWARE:
            fields = {**item, 'active': True, 'stock': 100,
                      'target_label': '收件人', 'target_help': '仅用于实物配送。'}
            pk = fields.pop('id')
            product, created = Product.objects.get_or_create(pk=pk, defaults=fields)
            self.stdout.write(f'{"已新增" if created else "已存在，保留原配置"}：{product.name}')
