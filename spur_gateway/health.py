"""Tunnel probes through the local HTTP CONNECT endpoint, without proxy bypass."""
import http.client
import time
from urllib.parse import urlsplit


def probe(url, port, timeout=8):
    target = urlsplit(url)
    if target.scheme != 'https' or not target.hostname or target.username or target.password:
        return False
    connection = http.client.HTTPSConnection('127.0.0.1', port, timeout=timeout)
    try:
        connection.set_tunnel(target.hostname, target.port or 443)
        connection.request('GET', (target.path or '/') + ('?' + target.query if target.query else ''))
        response = connection.getresponse()
        return 200 <= response.status < 400
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def tunnel_health(settings, port):
    started = time.monotonic()
    timeout = float(settings.get('SPUR_HEALTH_TIMEOUT', 8))
    primary = settings.get('SPUR_PROBE_PRIMARY', 'https://www.google.com/generate_204')
    secondary = settings.get('SPUR_PROBE_SECONDARY', 'https://www.facebook.com/favicon.ico,https://www.instagram.com/favicon.ico')
    healthy = probe(primary, port, timeout) and any(
        probe(url.strip(), port, timeout) for url in secondary.split(',') if url.strip())
    return healthy, round((time.monotonic() - started) * 1000)
