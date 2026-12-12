from decimal import Decimal
from urllib.parse import urlencode

from django.conf import settings
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from .models import Product
from .usdt import networks

COVERS = {'GPT': 'chatgpt.webp', 'Gemini': 'gemini.png', 'Claude Code': 'claude.webp',
          'eSIM 空白卡': 'esim-card.png', 'eSIM 读卡器': 'esim-reader-01.png'}
CATALOG_PLATFORMS = tuple(COVERS)
NETWORK_PLATFORMS = ('eSIM 空白卡', 'eSIM 读卡器')
# 前端分类：eSIM 空白卡和读卡器在展示层合并为「网络设备」，商品 platform 字段保持不变。
CATEGORIES = (('GPT', 'GPT'), ('Gemini', 'Gemini'), ('Claude Code', 'Claude Code'),
              ('network', '网络设备'))
CATEGORY_PLATFORMS = {key: (NETWORK_PLATFORMS if key == 'network' else (key,))
                      for key, _ in CATEGORIES}
SERVICE_SLUGS = {platform.lower().replace(' ', '-'): platform for platform in CATALOG_PLATFORMS}
SERVICE_SLUGS.update({key.lower(): key for key, _ in CATEGORIES})
SERVICE_SLUGS.update({'esim-card': 'network', 'esim-reader': 'network'})
USDT_NETWORK_LABELS = {
    'tron': 'TRON (TRC-20)',
    'tron-shasta': 'TRON (TRC-20)',
    'bsc': 'BSC (BEP-20)',
    'bsc-testnet': 'BSC (BEP-20)',
}


def available_products():
    return Product.objects.filter(Q(sale_cents__gt=0) | Q(platform__in=Product.PHYSICAL_PLATFORMS, usdt_cents__gt=0),
                                  platform__in=CATALOG_PLATFORMS, active=True).order_by('sale_cents', 'name', 'pk')


def display_price(product):
    product.price_text = f'{Decimal(product.sale_cents) / 100:.2f}' if product.sale_cents is not None else ''
    product.detail_url = reverse('product-detail', args=[product.pk])
    product.cover = 'products/' + COVERS[product.platform]
    product.usdt_price_text = f'{Decimal(product.usdt_cents) / 100:.2f}' if product.usdt_cents else None
    product.gallery = [f'products/esim-reader-{index:02d}.png' for index in range(2, 6)] if product.platform == 'eSIM 读卡器' else []
    return product


def payment_network_labels(product):
    if not product.usdt_cents or product.is_physical and not product.stock:
        return []
    if not product.is_physical and (product.platform != 'GPT' or product.sale_cents > settings.MAX_ORDER_CENTS):
        return []
    return [USDT_NETWORK_LABELS[network] for network in networks()]


@require_GET
def catalog(request):
    products = [display_price(product) for product in available_products()]
    for product in products:
        product.usdt_network_labels = payment_network_labels(product)
    selected = request.GET.get('type', 'all')
    # 兼容旧链接：?type=eSIM%20空白卡 / eSIM%20读卡器 统一落到「网络设备」。
    if selected in NETWORK_PLATFORMS:
        selected = 'network'
    if selected not in ('all', *CATEGORY_PLATFORMS):
        raise Http404('商品类型不存在。')
    groups = []
    for key, label in CATEGORIES:
        platforms = CATEGORY_PLATFORMS[key]
        plans = [product for product in products if product.platform in platforms]
        if selected in ('all', key):
            groups.append({'key': key, 'label': label, 'products': plans})
    return render(request, 'catalog.html', {'groups': groups, 'selected': selected,
                                           'categories': [{'key': key, 'label': label} for key, label in CATEGORIES]})


@require_GET
def detail(request, pk):
    product = display_price(get_object_or_404(available_products(), pk=pk))
    usdt_network_labels = payment_network_labels(product)
    usdt_price_text = None
    if (product.is_physical or product.platform == 'GPT' and product.sale_cents <= settings.MAX_ORDER_CENTS) and product.usdt_cents:
        if usdt_network_labels:
            units, cents = divmod(product.usdt_cents, 100)
            usdt_price_text = f'{units}.{cents:02d}' if cents else str(units)
    if product.is_physical:
        usdt_price_text = product.usdt_price_text
    return render(request, 'product_detail.html', {
        'product': product,
        'usdt_network_labels': usdt_network_labels,
        'usdt_price_text': usdt_price_text,
        'mbd_url': settings.MBD_PAY_URLS.get(product.name),
    })


@require_GET
def service_detail(request, platform):
    canonical = SERVICE_SLUGS.get(platform)
    if canonical is None:
        raise Http404('商品类型不存在。')
    return redirect(reverse('catalog') + '?' + urlencode({'type': canonical}))


@require_GET
def manage(request):
    # The management shell exposes no product data. Its API requires a fresh admin login.
    response = render(request, 'products_admin.html',
                      {'platforms': CATALOG_PLATFORMS, 'admin_section': 'products'})
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    return response
