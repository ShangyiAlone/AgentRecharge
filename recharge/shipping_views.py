"""Operator-only fulfillment for physical USDT orders."""
import json

from django.db import transaction
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from .models import USDTCheckout
from .security import Problem, decrypt, text_field, throttle
from .services import audit
from .views import endpoint


@require_GET
def manage(request):
    response = render(request, 'shipments_admin.html', {'admin_section': 'shipments'})
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    return response


@endpoint(['GET'], staff=True)
def orders(request, data):
    query = USDTCheckout.objects.filter(fulfillment='physical', txid__isnull=False).order_by('-confirmed_at')
    return {'items': [{
        'id': str(order.pk), 'product_name': order.product_name,
        'amount': f'{order.micro_amount // 1_000_000}.{order.micro_amount % 1_000_000:06d}', 'network': order.network,
        'test_only': order.network in ('tron-shasta', 'bsc-testnet'),
        'shipping': json.loads(decrypt(order.shipping_encrypted)) if order.shipping_encrypted else {},
        'carrier': order.carrier, 'tracking_number': order.tracking_number,
        'confirmed_at': order.confirmed_at, 'shipped_at': order.shipped_at,
    } for order in query[:200]]}


@endpoint(['POST'], staff=True)
def ship(request, data, pk):
    throttle('ops_ship', str(request.user.pk), 60, 600)
    carrier = text_field(data, 'carrier', maximum=60)
    tracking = text_field(data, 'tracking_number', maximum=100)
    with transaction.atomic():
        order = USDTCheckout.objects.select_for_update().get(pk=pk, fulfillment='physical')
        if not order.txid or order.network in ('tron-shasta', 'bsc-testnet'):
            raise Problem('仅已付款的真实实物订单可以登记发货。', 409)
        if order.shipped_at:
            if order.carrier == carrier and order.tracking_number == tracking:
                return {'ok': True}
            raise Problem('该订单已经发货，请核对现有物流信息。', 409)
        order.carrier, order.tracking_number, order.shipped_at = carrier, tracking, timezone.now()
        order.save(update_fields=['carrier', 'tracking_number', 'shipped_at'])
        audit(request.user, 'shipment.shipped', order)
    return {'ok': True}
