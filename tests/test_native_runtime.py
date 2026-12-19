import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

from spur_gateway.runtime import InstanceLock, Runtime, atomic_json, check_ports


class NativeTests(unittest.TestCase):
    def test_atomic_json(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'config.json'
            atomic_json(path, {'old': True})
            atomic_json(path, {'new': True})
            self.assertEqual(json.loads(path.read_text()), {'new': True})
            self.assertEqual(list(Path(root).iterdir()), [path])

    def test_lock_released(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'lock'
            with InstanceLock(path):
                with self.assertRaises(RuntimeError):
                    with InstanceLock(path):
                        pass
            with InstanceLock(path):
                pass

    def test_port_conflict(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            sock.listen()
            with self.assertRaises(OSError):
                check_ports([sock.getsockname()[1]])
        with self.assertRaises(ValueError):
            check_ports([8128, 8128])

    def test_failed_validation_preserves_config(self):
        with tempfile.TemporaryDirectory() as root:
            runtime = Runtime(root, 'sing-box', {'SPUR_MOCK': '1'})
            path = Path(root) / 'config.json'
            atomic_json(path, {'old': True})
            with patch('spur_gateway.runtime.check_ports'), patch('spur_gateway.runtime.subprocess.run', side_effect=OSError):
                with self.assertRaises(OSError):
                    runtime.prepare()
            self.assertEqual(json.loads(path.read_text()), {'old': True})
            self.assertFalse((Path(root) / 'candidate.json').exists())
            runtime.handler.close()

    def test_mock_loopback(self):
        with tempfile.TemporaryDirectory() as root:
            runtime = Runtime(root, 'sing-box', {'SPUR_MOCK': '1'})
            with patch('spur_gateway.runtime.check_ports'), patch('spur_gateway.runtime.subprocess.run'):
                runtime.prepare()
            config = json.loads((Path(root) / 'config.json').read_text())
            self.assertTrue(all(i['listen'] == '127.0.0.1' for i in config['inbounds']))
            runtime.handler.close()

    def test_only_owned_child_is_terminated(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as root:
            runtime = Runtime(root, 'sing-box', {'SPUR_MOCK': '1'})
            child = Mock()
            child.poll.return_value = None
            runtime.child = child
            runtime.terminate()
            child.terminate.assert_called_once_with()
            child.wait.assert_called_once_with(timeout=10)
            child.kill.assert_not_called()
            runtime.handler.close()

    def test_restart_after_core_exit_and_stop(self):
        from unittest.mock import Mock
        from spur_gateway.runtime import ListenPorts
        with tempfile.TemporaryDirectory() as root:
            runtime = Runtime(root, 'sing-box', {'SPUR_MOCK': '1'})
            child = Mock()
            child.pid = 42
            child.poll.return_value = 1
            starts = []

            def spawn(*args, **kwargs):
                starts.append(args)
                if len(starts) == 2:
                    runtime.stop.set()
                return child

            with patch.object(runtime, 'prepare', return_value=ListenPorts()), patch('spur_gateway.runtime.check_ports'), patch('spur_gateway.runtime.subprocess.Popen', side_effect=spawn):
                runtime.run()
            self.assertEqual(len(starts), 2)
            self.assertEqual(json.loads((Path(root) / 'status.json').read_text())['state'], 'disconnected')
            child.terminate.assert_not_called()


class HealthTests(unittest.TestCase):
    def test_https_connect_no_environment_bypass(self):
        from spur_gateway.health import probe
        with patch('spur_gateway.health.http.client.HTTPSConnection') as factory:
            factory.return_value.getresponse.return_value.status = 204
            with patch.dict('os.environ', {'NO_PROXY': '*', 'HTTPS_PROXY': 'http://wrong:1'}):
                self.assertTrue(probe('https://example.org/a?q=b', 8128))
            factory.assert_called_once_with('127.0.0.1', 8128, timeout=8)
            connection = factory.return_value
            connection.set_tunnel.assert_called_once_with('example.org', 443)
            connection.request.assert_called_once_with('GET', '/a?q=b')
            connection.close.assert_called_once()

    def test_probe_failure_closes_connection(self):
        from spur_gateway.health import probe
        with patch('spur_gateway.health.http.client.HTTPSConnection') as factory:
            factory.return_value.getresponse.side_effect = OSError
            self.assertFalse(probe('https://example.org/', 8128))
            factory.return_value.close.assert_called_once()
        self.assertFalse(probe('http://example.org/', 8128))
        self.assertFalse(probe('https://user:password@example.org/', 8128))

    def test_primary_and_one_secondary_required(self):
        from spur_gateway.health import tunnel_health
        settings = {'SPUR_PROBE_PRIMARY': 'https://primary', 'SPUR_PROBE_SECONDARY': 'https://a, https://b'}
        with patch('spur_gateway.health.probe', side_effect=[True, False, True]) as probe:
            self.assertTrue(tunnel_health(settings, 8128)[0])
            self.assertEqual(probe.call_count, 3)
        with patch('spur_gateway.health.probe', return_value=False) as probe:
            self.assertFalse(tunnel_health(settings, 8128)[0])
            self.assertEqual(probe.call_count, 1)

    def test_listening_ports_do_not_imply_connected(self):
        from unittest.mock import Mock
        from spur_gateway.runtime import ListenPorts
        with tempfile.TemporaryDirectory() as root:
            runtime = Runtime(root, 'sing-box', {})
            child = Mock(pid=42)
            child.poll.return_value = None
            states = []

            def record(path, value):
                states.append(value)
                runtime.stop.set()

            with patch.object(runtime, 'prepare', return_value=ListenPorts()), patch.object(runtime, 'ready', return_value=True), patch('spur_gateway.runtime.check_ports'), patch('spur_gateway.runtime.subprocess.Popen', return_value=child), patch('spur_gateway.runtime.tunnel_health', return_value=(False, 50)), patch('spur_gateway.runtime.atomic_json', side_effect=record):
                runtime.run()
            self.assertEqual(states[0]['state'], 'degraded')
            self.assertTrue(states[0]['process_alive'])
            self.assertTrue(states[0]['inbounds_ready'])
            self.assertFalse(states[0]['tunnel_healthy'])
            child.terminate.assert_called_once()

    def test_spawn_error_retried(self):
        from unittest.mock import Mock
        from spur_gateway.runtime import ListenPorts
        with tempfile.TemporaryDirectory() as root:
            runtime = Runtime(root, 'sing-box', {})
            child = Mock()
            child.poll.return_value = 1

            def spawn(*args, **kwargs):
                runtime.stop.set()
                return child

            attempts = []
            def retry(*args, **kwargs):
                attempts.append(1)
                if len(attempts) == 1:
                    raise OSError('port occupied')
                return spawn()
            with patch.object(runtime, 'prepare', return_value=ListenPorts()), patch('spur_gateway.runtime.check_ports'), patch('spur_gateway.runtime.subprocess.Popen', side_effect=retry):
                runtime.run()
            self.assertEqual(len(attempts), 2)


class CommandTests(unittest.TestCase):
    def test_environment_removes_gateway_secrets_and_overrides_proxies(self):
        from spur_gateway.commands import command_environment
        with patch.dict('os.environ', {'SPUR_SUB_URL': 'secret', 'spur_control_token': 'secret', 'PATH': '/bin', 'ALL_PROXY': 'wrong'}, clear=True):
            env = command_environment({'SOCKS_PORT': 1234, 'HTTP_PORT': 5678})
        self.assertFalse(any(key.upper().startswith('SPUR_') for key in env))
        self.assertEqual(env['PATH'], '/bin')
        self.assertEqual(env['ALL_PROXY'], 'socks5h://127.0.0.1:1234')
        self.assertEqual(env['https_proxy'], 'http://127.0.0.1:5678')
        self.assertEqual(env['NO_PROXY'], 'localhost,127.0.0.1')

    def test_frozen_invocation(self):
        from spur_gateway.commands import invocation
        import sys
        with patch.object(sys, 'frozen', True, create=True):
            self.assertEqual(invocation(), [sys.executable])

    def test_up_timeout_stops_owned_daemon(self):
        from spur_gateway.__main__ import main
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as root:
            atomic_json(Path(root) / 'control.json', {'pid': 321})
            child = Mock(pid=321)
            child.poll.return_value = None
            calls = []
            def request(directory, command):
                calls.append(command)
                if len(calls) == 1:
                    raise OSError('not started')
                return {'state': 'connecting'}
            with patch('spur_gateway.__main__.request', side_effect=request), patch('spur_gateway.__main__.subprocess.Popen', return_value=child), patch('time.sleep'), patch('sys.stderr'):
                self.assertEqual(main(['--data-dir', root, 'up']), 1)
            self.assertEqual(calls[-1], 'stop')
            child.wait.assert_called_once_with(timeout=60)
            child.terminate.assert_not_called()

    def test_up_timeout_does_not_stop_replacement_daemon(self):
        from spur_gateway.__main__ import main
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as root:
            atomic_json(Path(root) / 'control.json', {'pid': 999})
            child = Mock(pid=321)
            child.poll.return_value = None
            with patch('spur_gateway.__main__.request', side_effect=[OSError()] + [{'state': 'connecting'}] * 200) as request, patch('spur_gateway.__main__.subprocess.Popen', return_value=child), patch('time.sleep'), patch('sys.stderr'):
                self.assertEqual(main(['--data-dir', root, 'up']), 1)
            self.assertTrue(all(call.args[1] == 'status' for call in request.call_args_list))
            child.terminate.assert_not_called()
