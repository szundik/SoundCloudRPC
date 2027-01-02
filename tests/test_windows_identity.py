"""Check the Windows identity in a child process without changing the test runner."""
import subprocess
import sys
import unittest


@unittest.skipUnless(sys.platform == "win32", "Windows taskbar identity")
class WindowsIdentityTests(unittest.TestCase):
    def test_explicit_identity_is_set(self):
        code = '''
import ctypes
import lyrics
lyrics.set_windows_app_identity()
value = ctypes.c_void_p()
result = ctypes.windll.shell32.GetCurrentProcessExplicitAppUserModelID(ctypes.byref(value))
assert result == 0, result
try:
    assert ctypes.wstring_at(value) == "Szundik.SoundCloudRPC.Lyrics.Desktop"
finally:
    ctypes.windll.ole32.CoTaskMemFree(value)
'''
        subprocess.run([sys.executable, "-c", code], check=True, timeout=20)
