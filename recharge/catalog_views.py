from decimal import Decimal
from urllib.parse import urlencode

from django.conf import settings
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from .models import Product
from .usdt import networks

COVERS = {'GPT': 'chatgpt.webp', 'Gemini': 'gemini.png', 'Claude Code': 'claude.webp'}
CATALOG_PLATFORMS = tuple(COVERS)
SERVICE_SLUGS = {platform.lower().replace(' ', '-'): platform for platform in CATALOG_PLATFORMS}
USDT_NETWORK_LABELS = {
    'tron': 'TRON (TRC-20)',
    'tron-shasta': 'TRON (TRC-20)',
    'bsc': 'BSC (BEP-20)',
    'bsc-testnet': 'BSC (BEP-20)',
}


def available_products():
    return Product.objects.filter(platform__in=CATALOG_PLATFORMS, active=True, sale_cents__gt=0).order_by('sale_cents', 'name', 'pk')


def display_price(product):
    product.price_text = f'{Decimal(product.sale_cents) / 100:.2f}'
    product.detail_url = reverse('product-detail', args=[product.pk])
    product.cover = 'products/' + COVERS[product.platform]
    return product


@require_GET
def catalog(request):
    products = [display_price(product) for product in available_products()]
    selected = request.GET.get('type', 'all')
    if selected not in ('all', *CATALOG_PLATFORMS):
        raise Http404('商品类型不存在。')
    groups = []
    for platform in CATALOG_PLATFORMS:
        plans = [product for product in products if product.platform == platform]
        if selected in ('all', platform):
            groups.append({'platform': platform, 'products': plans})
    return render(request, 'catalog.html', {'groups': groups, 'selected': selected,
                                           'platforms': CATALOG_PLATFORMS})


@require_GET
def detail(request, pk):
    product = display_price(get_object_or_404(available_products(), pk=pk))
    usdt_network_labels = []
    usdt_price_text = None
    if product.platform == 'GPT' and product.usdt_cents and product.sale_cents <= settings.MAX_ORDER_CENTS:
        usdt_network_labels = [USDT_NETWORK_LABELS[network] for network in networks()]
        if usdt_network_labels:
            units, cents = divmod(product.usdt_cents, 100)
            usdt_price_text = f'{units}.{cents:02d}' if cents else str(units)
    return render(request, 'product_detail.html', {
        'product': product,
        'usdt_network_labels': usdt_network_labels,
        'usdt_price_text': usdt_price_text,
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
    response = render(request, 'products_admin.html', {'platforms': CATALOG_PLATFORMS})
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    return response
