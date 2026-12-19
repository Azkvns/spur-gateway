"""Portable process supervisor. No process discovery or shell commands."""
from __future__ import annotations

import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import secrets
import socket
import shutil
import sys
import subprocess
import threading
import time
import urllib.request

from .health import tunnel_health
from .policy import Policy, Clash
from .security import private_directory
from .processes import CoreProcess

from docker.render_lib.singbox import ListenPorts, render_config
from docker.render_lib.subscription import decode_subscription
from docker.render_lib.vless import parse_links


def data_directory():
    if os.name == 'nt':
        return Path(os.environ['LOCALAPPDATA']) / 'Spur Gateway'
    return Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'spur-gateway'


def atomic_json(path, value):
    temporary = path.with_name(path.name + '.' + secrets.token_hex(8))
    try:
        with open(temporary, 'x', encoding='utf-8') as stream:
            if os.name != 'nt':
                os.chmod(temporary, 0o600)
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class InstanceLock:
    def __init__(self, path):
        self.path = path
        self.stream = None

    def __enter__(self):
        self.stream = open(self.path, 'a+b')
        try:
            if self.path.stat().st_size == 0:
                self.stream.write(b'0')
                self.stream.flush()
            self.stream.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.stream.close()
            raise RuntimeError('Gateway already running') from None
        return self

    def __exit__(self, *args):
        self.stream.close()


def check_ports(ports):
    if len(set(ports)) != len(ports) or any(not 1 <= p <= 65535 for p in ports):
        raise ValueError('Ports must be distinct and in 1..65535')
    sockets = []
    try:
        for port in ports:
            sock = socket.socket()
            sockets.append(sock)
            sock.bind(('127.0.0.1', port))
    finally:
        for sock in sockets:
            sock.close()


class Runtime:
    def __init__(self, directory, binary, settings):
        self.directory = private_directory(directory, service=bool(settings.get("SPUR_SERVICE")))
        self.binary = str(Path(shutil.which(binary) or binary).resolve())
        self.settings = settings
        self.stop = threading.Event()
        self.child = None
        self.reload = threading.Event()
        self.policy = None
        self.log = logging.Logger('spur.runtime')
        self.handler = RotatingFileHandler(self.directory / 'runtime.log', maxBytes=2**20, backupCount=3)
        self.log.addHandler(self.handler)
        self.log.setLevel(logging.INFO)

    def prepare(self):
        ports = ListenPorts(int(self.settings.get('SOCKS_PORT', 1090)), int(self.settings.get('HTTP_PORT', 8128)))
        if len({ports.socks, ports.http, 9090}) != 3 or any(not 1 <= port <= 65535 for port in (ports.socks, ports.http)):
            raise ValueError('Proxy ports must be distinct and in 1..65535')
        mock = str(self.settings.get('SPUR_MOCK', '0')) == '1'
        outbounds = []
        if not mock:
            url = self.settings.get('SPUR_SUB_URL', '')
            if not url.startswith('https://'):
                raise ValueError('An HTTPS subscription URL is required')
            # Never inherit the system proxy: it can point back at this gateway.
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(url, timeout=30) as response:
                body = response.read(8 * 1024 * 1024 + 1)
            if len(body) > 8 * 1024 * 1024:
                raise ValueError('Subscription exceeds size limit')
            outbounds = parse_links(decode_subscription(body.decode()))
            if not outbounds:
                raise ValueError('Subscription contains no supported servers')
        config = render_config(outbounds, ports=ports, mock=mock)
        for inbound in config['inbounds']:
            inbound['listen'] = '127.0.0.1'
        for inbound in config['inbounds']:
            inbound['listen'] = self.settings.get('SPUR_LISTEN', '127.0.0.1')
        if 'experimental' in config:
            self.clash_secret = getattr(self, 'clash_secret', secrets.token_urlsafe(32))
            config['experimental']['clash_api']['secret'] = self.clash_secret
            self.policy = Policy(self.directory, self.settings, Clash(self.clash_secret))
        candidate = self.directory / 'candidate.json'
        atomic_json(candidate, config)
        try:
            subprocess.run([self.binary, 'check', '-c', str(candidate)], **({'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
            os.replace(candidate, self.directory / 'config.json')
        finally:
            candidate.unlink(missing_ok=True)
        return ports

    def ready(self, ports):
        for port in (ports.socks, ports.http):
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=.2):
                    pass
            except OSError:
                return False
        return self.child.poll() is None

    def run(self):
        with InstanceLock(self.directory / 'runtime.lock'):
            self._run_locked()

    def _run_locked(self):
        try:
            ports = self.prepare()
            refreshed = forced_refresh = time.monotonic()
            delay = 1
            while not self.stop.is_set():
                try:
                    check_ports([ports.socks, ports.http, 9090])
                    self.child = CoreProcess([self.binary, 'run', '-c', str(self.directory / 'config.json')])
                    deadline = time.monotonic() + 15
                    next_probe = 0
                    healthy, latency = False, None
                    bootstrapped = False
                    while not self.stop.wait(.2):
                        alive = self.child.poll() is None
                        ready = alive and self.ready(ports)
                        if ready and time.monotonic() >= next_probe:
                            if self.policy and not bootstrapped:
                                try:
                                    self.policy.bootstrap()
                                    bootstrapped = True
                                except (OSError, ValueError):
                                    pass
                            healthy, latency = tunnel_health(self.settings, ports.http)
                            if self.policy:
                                try:
                                    self.policy.tick(healthy)
                                except (OSError, ValueError):
                                    self.log.warning('Selector temporarily unavailable')
                            now = time.monotonic()
                            refresh_due = now - refreshed >= float(self.settings.get('SPUR_SUB_REFRESH_INTERVAL', 86400))
                            force_due = not healthy and now - forced_refresh >= float(self.settings.get('SPUR_SUB_REFRESH_FAIL_COOLDOWN', 900))
                            if self.reload.is_set() or refresh_due or force_due:
                                refreshed = now
                                if force_due:
                                    forced_refresh = now
                                explicit = self.reload.is_set()
                                self.reload.clear()
                                previous = (self.directory / 'config.json').read_bytes()
                                try:
                                    if explicit and (self.directory / 'settings.json').exists():
                                        self.settings.update(json.loads((self.directory / 'settings.json').read_text(encoding='utf-8')))
                                    updated_ports = self.prepare()
                                    if previous != (self.directory / 'config.json').read_bytes():
                                        ports = updated_ports
                                        break
                                except (OSError, ValueError, subprocess.SubprocessError):
                                    self.log.warning('Subscription refresh failed; retaining configuration')
                            next_probe = time.monotonic() + float(self.settings.get('SPUR_PROBE_INTERVAL', 30))
                        alive = self.child.poll() is None
                        ready = ready and alive
                        state = 'connected' if ready and healthy else ('degraded' if ready else 'connecting')
                        atomic_json(self.directory / 'status.json', {
                            'state': state, 'pid': self.child.pid,
                            'process_alive': alive, 'inbounds_ready': ready,
                            'tunnel_healthy': ready and healthy, 'probe_latency_ms': latency,
                            'server': self.policy.server if self.policy else '',
                            'server_latency_ms': self.policy.latency if self.policy else None})
                        if ready:
                            delay = 1
                        if not alive or (not ready and time.monotonic() > deadline):
                            break
                except OSError:
                    self.log.warning('Core unavailable; retrying')
                    atomic_json(self.directory / 'status.json', {
                        'state': 'reconnecting', 'process_alive': False,
                        'inbounds_ready': False, 'tunnel_healthy': False})
                finally:
                    self.terminate()
                if not self.stop.is_set():
                    self.log.warning('Core exited or failed readiness; retrying')
                    self.stop.wait(delay)
                    delay = min(delay * 2, 60)
        finally:
            self.terminate()
            atomic_json(self.directory / 'status.json', {'state': 'disconnected', 'process_alive': False, 'inbounds_ready': False, 'tunnel_healthy': False})
            self.log.removeHandler(self.handler)
            self.handler.close()

    def terminate(self):
        if self.child is not None and self.child.poll() is None:
            self.child.terminate()
            try:
                self.child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()
        self.child = None
