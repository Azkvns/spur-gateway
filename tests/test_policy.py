import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from spur_gateway.policy import Policy


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.clash = Mock()
        self.clash.proxy_group.return_value = {'now': 'a', 'all': ['a', 'b', 'c']}
        self.clash.delay.side_effect = lambda tag: {'a': 250, 'b': 40, 'c': 90}[tag]
        self.policy = Policy(self.root, {}, self.clash)

    def test_auto_missing_and_empty_are_distinct(self):
        self.assertEqual(self.policy.allowed(['a', 'b']), ['a', 'b'])
        (self.root / 'auto').write_text('')
        self.assertEqual(self.policy.allowed(['a', 'b']), [])
        self.policy.bootstrap()
        self.clash.switch.assert_not_called()

    def test_bootstrap_prefers_fastest_vision(self):
        (self.root / 'config.json').write_text(json.dumps({'outbounds': [{'tag': 'a', 'flow': 'xtls-rprx-vision'}, {'tag': 'c', 'flow': 'xtls-rprx-vision'}]}))
        self.policy.bootstrap()
        self.clash.switch.assert_called_once_with('c')

    def test_pin_overrides_automatic_selection(self):
        (self.root / 'pin').write_text('a')
        self.policy.bootstrap()
        self.clash.switch.assert_called_once_with('a')
        self.clash.delay.assert_not_called()

    def test_missing_lock_is_preserved_and_prevents_failover(self):
        (self.root / 'lock').write_text('missing')
        self.policy.bootstrap()
        for _ in range(5):
            self.policy.tick(False)
        self.clash.switch.assert_not_called()
        self.assertEqual((self.root / 'lock').read_text(), 'missing')

    def test_failover_hysteresis_clears_pin_and_closes_old_sessions(self):
        (self.root / 'pin').write_text('a')
        for _ in range(2):
            self.policy.tick(False)
        self.clash.switch.assert_not_called()
        self.policy.tick(False)
        self.clash.switch.assert_called_once_with('b')
        self.clash.close_tag.assert_called_once_with('a')
        self.assertFalse((self.root / 'pin').exists())

    def test_failover_respects_allowlist(self):
        (self.root / 'auto').write_text('c\n')
        for _ in range(3):
            self.policy.tick(False)
        self.clash.switch.assert_called_once_with('c')

    def test_rotation_waits_for_idle_and_keeps_sessions(self):
        self.policy.last_rotation = 0
        self.clash.call.return_value = {'connections': [{'id': 'active'}]}
        self.policy.tick(True)
        self.clash.switch.assert_not_called()
        self.clash.call.return_value = {'connections': []}
        self.policy.tick(True)
        self.clash.switch.assert_called_once_with('b')
        self.clash.close_tag.assert_not_called()

    def test_pin_rotation_does_not_consume_interval(self):
        self.policy.last_rotation = 0
        (self.root / 'pin').write_text('a')
        self.policy.tick(True)
        self.assertEqual(self.policy.last_rotation, 0)
        self.clash.switch.assert_not_called()
