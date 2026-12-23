"""Command launch helpers shared by source and frozen entry points."""
import os
import shutil
import sys


def invocation():
    if getattr(sys, 'frozen', False):
        return [sys.executable]
    return [sys.executable, '-m', 'spur_gateway']


def command_environment(settings):
    # Gateway configuration is private to the supervisor. Keep ordinary application
    # environment (PATH, locale, credentials requested by the invoked application).
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith('SPUR_') and key.upper() not in
           {'SOCKS_PORT', 'HTTP_PORT', 'CLASH_SECRET', 'SUB_URL'}}
    socks = int(settings.get('SOCKS_PORT', os.environ.get('SOCKS_PORT', 1090)))
    http = int(settings.get('HTTP_PORT', os.environ.get('HTTP_PORT', 8128)))
    if any(not 1 <= port <= 65535 for port in (socks, http)):
        raise ValueError('Ports must be in 1..65535')
    for key, value in {
        'ALL_PROXY': 'socks5h://127.0.0.1:%d' % socks,
        'HTTP_PROXY': 'http://127.0.0.1:%d' % http,
        'HTTPS_PROXY': 'http://127.0.0.1:%d' % http,
        'NO_PROXY': 'localhost,127.0.0.1',
    }.items():
        env[key] = env[key.lower()] = value
    return env


def ssh_environment(env, command, port):
    # Match the existing wrapper on systems with OpenBSD netcat. Windows SSH
    # forwarding requires a bundled connector and is not implemented here.
    if command in ('git', 'ssh', 'scp', 'rsync') and shutil.which('nc') and os.name != 'nt':
        proxy = 'nc -X 5 -x 127.0.0.1:%d %%h %%p' % port
        env['GIT_SSH_COMMAND'] = "ssh -o ProxyCommand='%s'" % proxy
        env['SSH_PROXY_COMMAND'] = proxy
