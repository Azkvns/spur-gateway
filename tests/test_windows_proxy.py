import json
from pathlib import Path
import tempfile
import unittest
from spur_gateway.windows_proxy import ProxyJournal, ProxyConflict


class Backend:
    def __init__(self):
        self.value = {'flags': 13, 'server': 'old:123', 'bypass': '*.example', 'pac': 'https://example/pac'}
    def read(self):
        return self.value.copy()
    def write(self, value):
        self.value = value.copy()


class ProxyTests(unittest.TestCase):
    def test_roundtrip_preserves_pac_auto_and_bypass(self):
        with tempfile.TemporaryDirectory() as root:
            backend = Backend()
            before = backend.read()
            journal = ProxyJournal(root, backend)
            session = journal.enable(8128, True)
            self.assertTrue(journal.owned())
            self.assertTrue(journal.restore(session))
            self.assertEqual(backend.read(), before)
            self.assertFalse(journal.path.exists())

    def test_not_enabled_until_healthy(self):
        with tempfile.TemporaryDirectory() as root:
            journal = ProxyJournal(root, Backend())
            with self.assertRaises(RuntimeError):
                journal.enable(8128, False)
            self.assertIsNone(journal.read())

    def test_conflict_does_not_overwrite_foreign_settings(self):
        with tempfile.TemporaryDirectory() as root:
            backend = Backend()
            journal = ProxyJournal(root, backend)
            journal.enable(8128, True)
            backend.value['pac'] = 'https://other/pac'
            foreign = backend.read()
            with self.assertRaises(ProxyConflict):
                journal.restore()
            self.assertEqual(backend.read(), foreign)
            self.assertTrue(journal.path.exists())

    def test_crash_before_apply_and_after_apply(self):
        for applied in (False, True):
            with self.subTest(applied=applied), tempfile.TemporaryDirectory() as root:
                backend = Backend()
                before = backend.read()
                journal = ProxyJournal(root, backend)
                journal.enable(8128, True)
                if not applied:
                    backend.write(before)
                recovered = ProxyJournal(root, backend)
                recovered.restore()
                self.assertEqual(backend.read(), before)

    def test_stale_guard_does_not_restore_new_session(self):
        with tempfile.TemporaryDirectory() as root:
            journal = ProxyJournal(root, Backend())
            journal.enable(8128, True)
            self.assertFalse(journal.restore('obsolete-session'))
            self.assertTrue(journal.owned())
