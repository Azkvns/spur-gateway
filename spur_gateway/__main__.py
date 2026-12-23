"""Native CLI: python -m spur_gateway. Docker CLI remains bin/spur-gw."""
import argparse
import hmac
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import signal
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .commands import invocation, command_environment, ssh_environment
from .runtime import Runtime, atomic_json, data_directory, InstanceLock


def request(directory, command):
    info = json.loads((directory / 'control.json').read_text())
    req = urllib.request.Request('http://127.0.0.1:%s/%s' % (info['port'], command),
                                 headers={'Authorization': 'Bearer ' + info['token']}, method='POST')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=5) as response:
        return json.load(response)


def serve(directory, binary):
    import secrets
    settings = dict(os.environ)
    settings_file = directory / 'settings.json'
    if settings_file.exists():
        settings.update(json.loads(settings_file.read_text()))
    runtime = Runtime(directory, binary, settings)
    for name in ('SIGTERM', 'SIGINT'):
        signal.signal(getattr(signal, name), lambda *_: runtime.stop.set())
    token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.headers.get('Origin') or not hmac.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + token):
                self.send_error(403)
                return
            if self.path not in ('/status', '/stop'):
                self.send_error(404)
                return
            if self.path == '/stop':
                runtime.stop.set()
            try:
                result = json.loads((directory / 'status.json').read_text())
            except FileNotFoundError:
                result = {'state': 'connecting'}
            body = json.dumps(result).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    # Separate daemon lock covers startup and control endpoint publication too.
    with InstanceLock(directory / 'daemon.lock'):
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        atomic_json(directory / 'status.json', {'state': 'connecting', 'process_alive': False, 'inbounds_ready': False, 'tunnel_healthy': False})
        atomic_json(directory / 'control.json', {'port': server.server_port, 'token': token, 'pid': os.getpid()})
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            runtime.run()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
            (directory / 'control.json').unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, default=data_directory())
    parser.add_argument('--binary', default=os.environ.get('SPUR_SING_BOX', 'sing-box'))
    parser.add_argument('command', choices=['up', 'down', 'restart', 'status', 'logs', 'doctor', '_serve', 'exec'])
    parser.add_argument('arguments', nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    directory = args.data_dir.resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        if args.command == '_serve':
            serve(directory, args.binary)
        elif args.command in ('down', 'status'):
            print(json.dumps(request(directory, 'stop' if args.command == 'down' else 'status')))
        elif args.command in ('up', 'restart'):
            import time
            if args.command == 'restart':
                request(directory, 'stop')
                for _ in range(150):
                    if not (directory / 'control.json').exists():
                        break
                    time.sleep(.1)
                else:
                    raise RuntimeError('Gateway did not stop')
            try:
                print(json.dumps(request(directory, 'status')))
                return 0
            except (OSError, ValueError):
                pass
            flags = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
            process = subprocess.Popen(invocation() + ['--data-dir', str(directory), '--binary', args.binary, '_serve'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)
            for _ in range(200):
                if process.poll() is not None:
                    raise RuntimeError('Gateway startup failed; run _serve for diagnostics')
                try:
                    state = request(directory, 'status')
                    if state['state'] == 'connected':
                        print(json.dumps(state))
                        return 0
                except (OSError, ValueError):
                    pass
                time.sleep(.1)
            # Only stop the daemon we just spawned. Its signal handler reaps the core.
            info = json.loads((directory / 'control.json').read_text())
            if info.get('pid') != process.pid:
                raise RuntimeError('Startup ownership changed; refusing to stop another daemon')
            request(directory, 'stop')
            process.wait(timeout=60)
            raise RuntimeError('Readiness timeout; startup stopped; inspect runtime.log')
        elif args.command == 'logs':
            print((directory / 'runtime.log').read_text())
        elif args.command == 'doctor':
            from .runtime import check_ports
            check_ports([1090, 8128, 9090])
            print('Default ports available. sing-box-extended must be supplied explicitly.')
        elif args.command == 'exec':
            if not args.arguments:
                parser.error('exec requires a command')
            settings = json.loads((directory / 'settings.json').read_text()) if (directory / 'settings.json').exists() else {}
            state = request(directory, 'status')
            if not state.get('inbounds_ready'):
                raise RuntimeError('Gateway inbound proxies are not ready; run up first')
            env = command_environment(settings)
            ssh_environment(env, Path(args.arguments[0]).stem, int(settings.get('SOCKS_PORT', os.environ.get('SOCKS_PORT', 1090))))
            return subprocess.call(args.arguments, env=env)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
