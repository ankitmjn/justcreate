"""Bounded HTTP to explicitly named services on the private deployment network."""
import http.client
import json
import os
import re
from urllib.parse import urlsplit


def request_service(origin, path, payload=None, *, timeout=5, limit=100000):
    parsed = urlsplit(origin)
    hosts = {'ai', 'ocr', '127.0.0.1', 'localhost'}
    extra = [h.strip() for h in os.getenv('PRIVATE_SERVICE_HOSTS', '').split(',') if h.strip()]
    if any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.railway\.internal', h) for h in extra):
        raise ValueError('Only explicit Railway private service names are allowed')
    hosts.update(extra)
    if (parsed.scheme != 'http' or parsed.hostname not in hosts
            or parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password):
        raise ValueError('A private service address is required')
    connection = http.client.HTTPConnection(parsed.hostname, parsed.port or 80, timeout=timeout)
    try:
        body = json.dumps(payload).encode() if isinstance(payload, dict) else payload
        content_type = 'application/json' if isinstance(payload, dict) else 'application/octet-stream'
        connection.request('GET' if payload is None else 'POST', path, body,
                           {'Content-Type': content_type})
        response = connection.getresponse()
        raw = response.read(limit + 1)
        # Never follow redirects, use ambient proxies, or include service error bodies.
        if len(raw) > limit or response.status != 200:
            raise ValueError('Private service unavailable')
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError('Invalid private service response')
        return result
    finally:
        connection.close()
