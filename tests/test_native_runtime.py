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
