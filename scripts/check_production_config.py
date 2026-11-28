#!/usr/bin/env python3
"""Reject a production deploy that still resolves to sample configuration.

Reads `docker compose config --format json` from stdin. The script only reads
paths and non-secret fields, and never prints environment values.
"""
import json
import pathlib
import sys

PLACEHOLDER_CIDR = '203.0.113.10'
PLACEHOLDER_DOMAINS = ('recharge.example.com',)
PLACEHOLDER_CONTACTS = ('ExampleSupport', 'ExampleChannel', '123456789',
                        '987654321', '15550100000')


def fail(message):
    print(f'部署前检查失败：{message}', file=sys.stderr)
    return 1


def environment(service):
    value = service.get('environment') or {}
    if isinstance(value, list):
        return dict(item.split('=', 1) for item in value if '=' in item)
    return value


def main():
    try:
        config = json.load(sys.stdin)
    except json.JSONDecodeError as error:
        return fail(f'无法解析 Compose 配置：{error}')
    services = config.get('services') or {}

    caddy_volumes = (services.get('caddy') or {}).get('volumes') or []
    source = next((volume.get('source') for volume in caddy_volumes
                   if volume.get('target') == '/etc/caddy/Caddyfile'), None)
    if not source:
        return fail('未找到 caddy 的 /etc/caddy/Caddyfile 挂载。')
    path = pathlib.Path(source)
    if not path.is_file():
        return fail(f'Caddyfile 不存在：{source}')
    text = path.read_text(encoding='utf-8')
    if PLACEHOLDER_CIDR in text:
        return fail('Caddyfile 仍使用示例可信代理 IP 203.0.113.10/32；'
                    '请在服务器创建 deploy/Caddyfile.server，并在 .env 设置 '
                    'CADDYFILE=./deploy/Caddyfile.server。')
    if 'trusted_proxies static' not in text:
        return fail('Caddyfile 未配置 trusted_proxies，访客 IP 与限流会失真。')

    app_env = environment(services.get('app') or {})
    caddy_env = environment(services.get('caddy') or {})
    raw_contacts = (app_env.get('CUSTOMER_CONTACTS') or '').strip()
    if not raw_contacts:
        return fail('CUSTOMER_CONTACTS 未配置，线上会回退到示例联系方式。')
    try:
        contacts = json.loads(raw_contacts)
    except json.JSONDecodeError:
        return fail('CUSTOMER_CONTACTS 不是合法 JSON。')
    if not isinstance(contacts, list) or not contacts:
        return fail('CUSTOMER_CONTACTS 必须是非空 JSON 数组。')
    joined = json.dumps(contacts, ensure_ascii=False)
    leaked = [value for value in PLACEHOLDER_CONTACTS if value in joined]
    if leaked:
        return fail(f'CUSTOMER_CONTACTS 仍包含示例值：{", ".join(leaked)}。')

    if (app_env.get('USDT_MODE') or '').strip() and not (app_env.get('USDT_MAIL_FROM') or '').strip():
        return fail('USDT 已启用但 USDT_MAIL_FROM 未配置，验证邮件会使用示例发件地址。')

    for name, value in (('SITE_DOMAIN', caddy_env.get('SITE_DOMAIN') or ''),
                        ('APP_ORIGIN', app_env.get('APP_ORIGIN') or '')):
        if not value:
            return fail(f'{name} 未配置。')
        if any(domain in value for domain in PLACEHOLDER_DOMAINS):
            return fail(f'{name} 仍是示例域名：{value}。')

    print(f'生产配置检查通过：Caddyfile={source}，联系方式 {len(contacts)} 项。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
