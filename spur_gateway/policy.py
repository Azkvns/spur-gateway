"""Selection policy shared by desktop, service and container supervisors."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request


class Clash:
    def __init__(self, secret, port=9090):
        self.secret, self.port = secret, port
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f'http://127.0.0.1:{self.port}' + path, data=data,
            headers={'Authorization': 'Bearer ' + self.secret, 'Content-Type': 'application/json'}, method=method)
        with self.opener.open(request, timeout=6) as response:
            raw = response.read(2**20)
        return json.loads(raw) if raw else {}

    def proxy_group(self):
        return self.call('GET', '/proxies/proxy')

    def switch(self, tag):
        self.call('PUT', '/proxies/proxy', {'name': tag})

    def close_tag(self, tag):
        for connection in self.call('GET', '/connections').get('connections', []):
            if tag and tag in connection.get('chains', []):
                self.call('DELETE', '/connections/' + urllib.parse.quote(connection['id'], safe=''))

    def delay(self, tag):
        try:
            return int(self.call('GET', '/proxies/' + urllib.parse.quote(tag, safe='') + '/delay?url=https://www.gstatic.com/generate_204&timeout=3000').get('delay', 0))
        except (OSError, ValueError):
            return 0


class Policy:
    def __init__(self, directory, settings, clash):
        self.directory, self.settings, self.clash = Path(directory), settings, clash
        self.failures = 0
        self.last_rotation = time.monotonic()
        self.server = ''
        self.latency = None

    def read(self, name):
        try:
            return (self.directory / name).read_text(encoding='utf-8').strip()
        except FileNotFoundError:
            return ''

    def allowed(self, members):
        path = self.directory / 'auto'
        if not path.exists():
            return members
        allowed = path.read_text(encoding='utf-8').splitlines()
        return [tag for tag in members if tag in allowed]

    def choose(self, members):
        # Prefer Vision outbounds, matching the original bootstrap behavior.
        try:
            config = json.loads((self.directory / 'config.json').read_text(encoding='utf-8'))
            vision = {item['tag'] for item in config['outbounds'] if item.get('flow') == 'xtls-rprx-vision'}
            candidates = [tag for tag in members if tag in vision] or members
        except (OSError, ValueError):
            candidates = members
        if not candidates:
            return ''
        with ThreadPoolExecutor(max_workers=min(8, len(candidates))) as pool:
            delays = list(pool.map(self.clash.delay, candidates))
        good = [(delay, tag) for tag, delay in zip(candidates, delays) if delay > 0]
        if good:
            self.latency, tag = min(good)
            return tag
        return candidates[0]

    def bootstrap(self):
        group = self.clash.proxy_group()
        members = group.get('all', [])
        lock, pin = self.read('lock'), self.read('pin')
        if pin and pin not in members:
            (self.directory / 'pin').unlink(missing_ok=True)
            pin = ''
        # A missing persistent lock stays recorded; never automatically choose a replacement.
        selected = lock or pin or self.choose(self.allowed(members))
        if selected in members:
            self.clash.switch(selected)
        self.server = selected if selected in members else group.get('now', '')

    def tick(self, healthy):
        group = self.clash.proxy_group()
        members, self.server = group.get('all', []), group.get('now', '')
        lock, pin = self.read('lock'), self.read('pin')
        if pin and pin not in members:
            (self.directory / 'pin').unlink(missing_ok=True)
            pin = ''
        if lock:
            if lock in members and self.server != lock:
                self.clash.switch(lock)
                self.server = lock
            return
        self.failures = 0 if healthy else self.failures + 1
        if not healthy:
            if self.failures < int(self.settings.get('SPUR_PROBE_FAILS', 3)):
                return
            (self.directory / 'pin').unlink(missing_ok=True)
            allowed = self.allowed(members)
            selected = self.choose(allowed)
            if selected == self.server and len(allowed) > 1:
                selected = allowed[(allowed.index(selected) + 1) % len(allowed)]
            if selected and selected != self.server:
                old = self.server
                self.clash.switch(selected)
                self.server = selected
                self.clash.close_tag(old)
            return
        if pin or time.monotonic() - self.last_rotation < float(self.settings.get('SPUR_ROTATE_INTERVAL', 1800)):
            return
        if self.clash.call('GET', '/connections').get('connections'):
            return
        self.last_rotation = time.monotonic()
        current_delay = self.clash.delay(self.server)
        for candidate in self.allowed(members):
            if candidate == self.server:
                continue
            delay = self.clash.delay(candidate)
            if current_delay > 0 and delay > 0 and (current_delay - delay >= int(self.settings.get('SPUR_UPGRADE_MIN_IMPROVE_MS', 80)) or delay <= current_delay * (1 - float(self.settings.get('SPUR_UPGRADE_MIN_IMPROVE_RATIO', .3)))):
                self.clash.switch(candidate)
                self.server, self.latency = candidate, delay
                return
