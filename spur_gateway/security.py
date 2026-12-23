"""Private state directory and explicit Windows ACLs."""
import os
from pathlib import Path


def current_sid():
    import win32api
    import win32con
    import win32security
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        return win32security.ConvertSidToStringSid(sid)
    finally:
        token.Close()


def private_directory(directory, service=False):
    path = Path(directory)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == 'nt':
        import win32security
        sid = 'BA' if service else current_sid()
        descriptor = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            f'D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;{sid})', 1)
        win32security.SetFileSecurity(str(path),
            win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
            descriptor)
    else:
        path.chmod(0o700)
    return path
