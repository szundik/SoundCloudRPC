"""Check the Windows identity in a child process without changing the test runner."""
import subprocess
import sys
import unittest


@unittest.skipUnless(sys.platform == "win32", "Windows taskbar identity")
class WindowsIdentityTests(unittest.TestCase):
    def test_native_taskbar_wrapper_has_both_icon_sizes(self):
        import ctypes
        from ctypes import wintypes
        import tkinter as tk
        import lyrics

        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        lyrics.set_soundcloud_window_icon(root)
        user32 = ctypes.windll.user32
        user32.GetParent.argtypes = [wintypes.HWND]
        user32.GetParent.restype = wintypes.HWND
        user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.SendMessageW.restype = wintypes.LPARAM
        wrapper = user32.GetParent(root.winfo_id())
        self.assertTrue(wrapper)
        self.assertEqual(user32.SendMessageW(wrapper, 0x7f, 0, 0), root._soundcloud_icon_handles[0])
        self.assertEqual(user32.SendMessageW(wrapper, 0x7f, 1, 0), root._soundcloud_icon_handles[1])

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
