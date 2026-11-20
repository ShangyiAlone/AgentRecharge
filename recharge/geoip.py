"""Look up the recorded session IP's geo for the admin order page.

Only the IP address is sent to the source; no order or account data leaves the platform.
"""
import ipaddress
import json
import urllib.request
from http.client import HTTPException

from .security import Problem

API_URL = 'https://ipwho.is/'
MAX_RESPONSE_BYTES = 65536


def lookup_ip(value):
    try:
        address = ipaddress.ip_address(str(value))
    except ValueError:
        raise Problem('账单 IP 归属地查询失败，请稍后重试。', 502) from None
    request = urllib.request.Request(API_URL + str(address),
                                     headers={'Accept': 'application/json', 'User-Agent': 'AgentRecharge/1.0'})
    try:
        opener = urllib.request.build_opener()
        with opener.open(request, timeout=8) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError('oversized response')
        payload = json.loads(raw)
        if not isinstance(payload, dict) or payload.get('success') is not True:
            raise ValueError('unexpected response')
        # Keep only display fields; discard coordinates and everything else.
        connection = payload.get('connection')
        geo = {'country_code': payload.get('country_code'), 'country': payload.get('country'),
               'region': payload.get('region'), 'city': payload.get('city')}
        if isinstance(connection, dict) and isinstance(connection.get('isp'), str):
            geo['isp'] = ' '.join(connection['isp'].split())[:120]
        if not geo['country_code'] and not geo['country'] and not geo['city']:
            raise ValueError('missing geo fields')
        return {name: value for name, value in geo.items() if isinstance(value, str) and value.strip()}
    except (OSError, ValueError, UnicodeError, HTTPException):
        raise Problem('账单 IP 归属地查询失败，请稍后重试。', 502) from None
