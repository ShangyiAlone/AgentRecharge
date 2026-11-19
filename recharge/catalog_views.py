from decimal import Decimal

from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from .models import Product

SERVICES = {
    'GPT': ('GPT 代充服务', '联系商家确认 GPT 会员方案、账号地区、价格及人工处理方式。', 'chatgpt.webp'),
    'Gemini': ('Gemini 代充服务', '联系商家确认 Gemini / Google AI 会员方案、账号地区、价格及人工处理方式。', 'gemini.png'),
    'Claude Code': ('Claude Code 服务', '联系商家确认 Claude Code 方案、价格及办理方式。', 'claude.webp'),
}
CATALOG_PLATFORMS = tuple(SERVICES)
SERVICE_SLUGS = {platform.lower().replace(' ', '-'): platform for platform in CATALOG_PLATFORMS}


def available_products():
    return Product.objects.filter(platform__in=CATALOG_PLATFORMS, active=True, sale_cents__gt=0).order_by('sale_cents', 'name', 'pk')


def service_product(platform):
    name, description, cover = SERVICES[platform]
    return {'platform': platform, 'name': name, 'description': description, 'is_service': True,
            'detail_url': reverse('service-detail', args=[platform.lower().replace(' ', '-')]),
            'price_text': None, 'cover': 'products/' + cover}


def display_price(product):
    product.price_text = f'{Decimal(product.sale_cents) / 100:.2f}'
    product.detail_url = reverse('product-detail', args=[product.pk])
    product.cover = 'products/' + SERVICES[product.platform][2]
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
            groups.append({'platform': platform, 'products': plans or [service_product(platform)]})
    return render(request, 'catalog.html', {'groups': groups, 'selected': selected,
                                           'platforms': CATALOG_PLATFORMS})


@require_GET
def detail(request, pk):
    product = display_price(get_object_or_404(available_products(), pk=pk))
    return render(request, 'product_detail.html', {'product': product})


@require_GET
def service_detail(request, platform):
    canonical = SERVICE_SLUGS.get(platform)
    if canonical is None:
        raise Http404('商品类型不存在。')
    return render(request, 'product_detail.html', {'product': service_product(canonical)})


@require_GET
def manage(request):
    # The management shell exposes no product data. Its API requires a fresh admin login.
    response = render(request, 'products_admin.html', {'platforms': CATALOG_PLATFORMS})
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    return response
