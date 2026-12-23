"""Current-user WinINet proxy settings and a compare-before-restore journal.

Never touches WinHTTP, routes, adapters, or another user's registry hive.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import uuid


class ProxyConflict(RuntimeError):
    pass


class WinInet:
    def __init__(self):
        if not hasattr(ctypes, 'WinDLL'):
            raise OSError('System proxy is supported only on Windows')
        self.dll = ctypes.WinDLL('wininet', use_last_error=True)
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.kernel.GlobalFree.argtypes = [ctypes.c_void_p]
        self.kernel.GlobalFree.restype = ctypes.c_void_p
        for name in ('InternetQueryOptionW', 'InternetSetOptionW'):
            function = getattr(self.dll, name)
            function.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p if name == 'InternetQueryOptionW' else wintypes.DWORD]
            function.restype = wintypes.BOOL

    def _options(self, value=None, query_flags=10):
        class Value(ctypes.Union):
            _fields_ = [('number', wintypes.DWORD), ('string', ctypes.c_void_p), ('time', wintypes.FILETIME)]
        class Option(ctypes.Structure):
            _fields_ = [('option', wintypes.DWORD), ('value', Value)]
        class Options(ctypes.Structure):
            _fields_ = [('size', wintypes.DWORD), ('connection', wintypes.LPWSTR), ('count', wintypes.DWORD), ('error', wintypes.DWORD), ('options', ctypes.POINTER(Option))]
        items = (Option * 4)()
        keepalive = []
        for item, number, key in zip(items, [query_flags if value is None else 1, 2, 3, 4], ['flags', 'server', 'bypass', 'pac']):
            item.option = number
            if value is not None:
                if key == 'flags':
                    item.value.number = int(value[key])
                else:
                    buffer = ctypes.create_unicode_buffer(value[key])
                    keepalive.append(buffer)
                    item.value.string = ctypes.cast(buffer, ctypes.c_void_p)
        options = Options(ctypes.sizeof(Options), None, 4, 0, items)
        if value is None:
            size = wintypes.DWORD(ctypes.sizeof(options))
            try:
                if not self.dll.InternetQueryOptionW(None, 75, ctypes.byref(options), ctypes.byref(size)):
                    raise ctypes.WinError(ctypes.get_last_error())
                result = {'flags': items[0].value.number}
                for item, key in zip(items[1:], ['server', 'bypass', 'pac']):
                    result[key] = ctypes.wstring_at(item.value.string) if item.value.string else ''
                return result
            finally:
                for item in items[1:]:
                    if item.value.string:
                        self.kernel.GlobalFree(item.value.string)
        if not self.dll.InternetSetOptionW(None, 75, ctypes.byref(options), ctypes.sizeof(options)):
            raise ctypes.WinError(ctypes.get_last_error())
        for flag in (39, 37):  # SETTINGS_CHANGED, REFRESH
            if not self.dll.InternetSetOptionW(None, flag, None, 0):
                raise ctypes.WinError(ctypes.get_last_error())

    def read(self):
        try:
            return self._options()
        except OSError:
            return self._options(query_flags=1)

    def write(self, value):
        self._options(value)


class ProxyJournal:
    def __init__(self, directory, backend=None):
        self.path = Path(directory) / 'proxy-journal.json'
        self.backend = backend or WinInet()

    def read(self):
        try:
            return json.loads(self.path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return None

    def enable(self, port, healthy):
        from .runtime import atomic_json
        if not healthy:
            raise RuntimeError('A healthy gateway is required before enabling system proxy')
        port = int(port)
        if not 1 <= port <= 65535:
            raise ValueError('Invalid HTTP proxy port')
        if self.read():
            raise ProxyConflict('Proxy recovery is required before a new session')
        before = self.backend.read()
        desired = {'flags': 3, 'server': f'http=127.0.0.1:{port};https=127.0.0.1:{port}',
                   'bypass': '<local>;localhost;127.*;[::1]', 'pac': ''}
        record = {'version': 1, 'session': uuid.uuid4().hex, 'before': before, 'desired': desired}
        # Write-ahead journal survives a crash between the OS write and acknowledgement.
        atomic_json(self.path, record)
        self.backend.write(desired)
        if self.backend.read() != desired:
            raise ProxyConflict('Another application changed proxy settings')
        return record['session']

    def restore(self, session=None):
        record = self.read()
        if not record or (session is not None and record['session'] != session):
            return False
        current = self.backend.read()
        if current == record['desired']:
            self.backend.write(record['before'])
            if self.backend.read() != record['before']:
                raise ProxyConflict('Proxy restoration was interrupted by another application')
        elif current != record['before']:
            # Keep the journal for diagnosis, but never overwrite someone else's configuration.
            raise ProxyConflict('System proxy belongs to another application; restoration skipped')
        self.path.unlink()
        return True

    def owned(self):
        record = self.read()
        return bool(record and self.backend.read() == record['desired'])
