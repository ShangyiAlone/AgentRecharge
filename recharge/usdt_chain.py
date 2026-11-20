"""Read-only verification of final TRC-20 and BEP-20 transfers."""
import hashlib
import json
import re
from http.client import HTTPException
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

TRANSFER_TOPIC = 'ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef'
BASE58 = '123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'
CONTRACTS = {
    'tron': 'TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t',
    'tron-shasta': 'TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf',
    'bsc': '0x55d398326f99059ff775485246999027b3197955',
}
TRON_ENDPOINTS = {'tron': 'https://api.trongrid.io', 'tron-shasta': 'https://api.shasta.trongrid.io'}


class ChainUnavailable(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    # Keep provider keys on the configured host.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def post_json(url, data, headers=None):
    request = Request(url, data=json.dumps(data).encode(),
                      headers={'Content-Type': 'application/json', **(headers or {})})
    try:
        with build_opener(NoRedirect).open(request, timeout=5) as response:
            return json.loads(response.read(1024 * 1024 + 1))
    except (URLError, OSError, ValueError, HTTPException):
        raise ChainUnavailable from None


def address_hex(network, address):
    if network.startswith('tron'):
        if not re.fullmatch(r'T[1-9A-HJ-NP-Za-km-z]{33}', address):
            raise ValueError('Invalid TRON address')
        number = 0
        for letter in address:
            number = number * 58 + BASE58.index(letter)
        raw = number.to_bytes((number.bit_length() + 7) // 8, 'big')
        if (len(raw) != 25 or raw[0] != 0x41
                or hashlib.sha256(hashlib.sha256(raw[:-4]).digest()).digest()[:4] != raw[-4:]):
            raise ValueError('Invalid TRON address')
        return raw[1:-4].hex()
    if not re.fullmatch(r'0x[0-9a-fA-F]{40}', address) or int(address, 16) == 0:
        raise ValueError('Invalid BSC address')
    return address[2:].lower()


def transfer_matches(order, logs, native_amount):
    contract = address_hex(order.network, order.contract)
    destination = address_hex(order.network, order.address).rjust(64, '0')
    expected = f'{native_amount:064x}'
    for event in logs:
        if event.get('removed'):
            continue
        topics = [topic.lower().removeprefix('0x') for topic in event.get('topics', [])]
        if (event.get('address', '').lower().removeprefix('0x') == contract
                and len(topics) == 3 and topics[0] == TRANSFER_TOPIC and topics[2] == destination
                and event.get('data', '').lower().removeprefix('0x') == expected):
            return True
    return False


def confirmed_payment(order, txid, *, tron_key, bsc_rpc):
    """Return True for a final matching payment, False for a mismatch, None while unconfirmed."""
    if order.network in TRON_ENDPOINTS:
        return _tron_payment(order, txid, tron_key)
    if order.network in ('bsc', 'bsc-testnet'):
        return _bsc_payment(order, txid, bsc_rpc)
    raise ChainUnavailable


def _tron_payment(order, txid, key):
    url = TRON_ENDPOINTS[order.network] + '/walletsolidity/gettransactioninfobyid'
    result = post_json(url, {'value': txid}, {'TRON-PRO-API-KEY': key} if key else {})
    if result == {}:
        return None
    if not isinstance(result, dict) or 'Error' in result or 'id' not in result:
        raise ChainUnavailable
    if result['id'].lower() != txid or result.get('result') == 'FAILED':
        return False
    if result.get('receipt', {}).get('result') != 'SUCCESS':
        return False
    return _in_window(order, result['blockTimeStamp']) and transfer_matches(
        order, result.get('log', []), order.micro_amount)


def _bsc_payment(order, txid, url):
    def rpc(method, *params):
        reply = post_json(url, {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params})
        if not isinstance(reply, dict) or 'error' in reply or 'result' not in reply:
            raise ChainUnavailable
        return reply['result']

    if rpc('eth_chainId') != ('0x38' if order.network == 'bsc' else '0x61'):
        raise ChainUnavailable
    receipt = rpc('eth_getTransactionReceipt', '0x' + txid)
    if receipt is None:
        return None
    if receipt.get('status') != '0x1' or receipt.get('transactionHash', '').lower() != '0x' + txid:
        return False
    finalized = rpc('eth_getBlockByNumber', 'finalized', False)
    if not finalized or int(receipt['blockNumber'], 16) > int(finalized['number'], 16):
        return None
    block = rpc('eth_getBlockByNumber', receipt['blockNumber'], False)
    if not block or block['hash'] != receipt['blockHash']:
        return None
    return _in_window(order, int(block['timestamp'], 16) * 1000) and transfer_matches(
        order, receipt.get('logs', []), order.micro_amount * 10**12)


def _in_window(order, timestamp_ms):
    return int(order.created_at.timestamp() * 1000) <= timestamp_ms <= int(order.expires_at.timestamp() * 1000)
