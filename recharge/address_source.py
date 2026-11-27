"""Read address fields from the fixed Oregon address source."""
import json
import re
import urllib.request
from http.client import HTTPException

from .security import Problem


SOURCE_URL = 'https://www.meiguodizhi.com/usa-address/oregon'
API_URL = 'https://www.meiguodizhi.com/api/v1/dz'
MAX_RESPONSE_BYTES = 65536


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_oregon_address():
    request = urllib.request.Request(
        API_URL,
        data=json.dumps({'path': '/usa-address/oregon', 'method': 'address'}).encode(),
        headers={'Content-Type': 'application/json', 'Accept': 'application/json',
                 'User-Agent': 'AgentRecharge/1.0', 'Referer': SOURCE_URL,
                 'Origin': 'https://www.meiguodizhi.com'},
    )
    try:
        # No user credentials or order information are sent to the source.
        opener = urllib.request.build_opener(NoRedirect())
        with opener.open(request, timeout=8) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError('oversized response')
        payload = json.loads(raw)
        if not isinstance(payload, dict) or payload.get('status') != 'ok':
            raise ValueError('unexpected response')
        source = payload.get('address')
        if not isinstance(source, dict):
            raise ValueError('missing address')
        # The upstream returns other generated data; keep only address fields.
        fields = {'street': 'Address', 'city': 'City', 'state': 'State',
                  'state_full': 'State_Full', 'postal_code': 'Zip_Code'}
        address = {}
        for name, key in fields.items():
            value = source.get(key)
            if (not isinstance(value, str) or not value.strip() or len(value) > 200
                    or any(ord(char) < 32 for char in value)):
                raise ValueError('invalid address field')
            address[name] = ' '.join(value.split())
        if (address['state'] != 'OR' or address['state_full'] != 'Oregon'
                or not re.fullmatch(r'\d{5}(?:-\d{4})?', address['postal_code'])):
            raise ValueError('unexpected region')
        return address
    except (OSError, ValueError, UnicodeError, HTTPException):
        raise Problem('地址暂时获取失败，请稍后重试。', 502) from None
