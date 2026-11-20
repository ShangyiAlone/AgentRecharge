"""Render the shared email for card and redemption code delivery."""
from django.conf import settings
from django.template.loader import render_to_string


CARD_TEMPLATE_VERSION = 1


def card_delivery(*, product_name, order_id, card_code, test_only, version, cover_path=None):
    redeem_url = settings.APP_ORIGIN + '/redeem'
    message = {
        'subject': f'AgentRecharge · {product_name}',
        'text': (f'订单 / Order: {order_id}\n卡密 / Code: {card_code}\n'
                 + ('仅供测试 / Test only.\n' if test_only else f'兑换 / Redeem: {redeem_url}\n')),
    }
    if version == 0:
        # Preserve the original payload for retries already started before the template upgrade.
        return message

    context = {
        'product_name': product_name,
        'order_id': str(order_id),
        'card_code': card_code,
        'test_only': test_only,
        'redeem_url': redeem_url,
        'store_url': settings.APP_ORIGIN,
        'cover_url': settings.APP_ORIGIN + settings.STATIC_URL + cover_path if cover_path else '',
    }
    message['html'] = render_to_string(f'email/card_delivery_v{version}.html', context)
    message['text'] = render_to_string(f'email/card_delivery_v{version}.txt', context)
    return message
