"""Exercise the graphical installer's success and failure reporting."""

import importlib.util
from pathlib import Path
import time
import tkinter as tk
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "installer_gui", Path(__file__).resolve().parents[1] / "install-linux-gui.py"
)
installer_gui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer_gui)


class InstallerGuiTests(unittest.TestCase):
    def test_installer_reports_success_and_passes_gui_flag(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        window = installer_gui.InstallerWindow(root)

        class FakeProcess:
            stdout = iter(["installed\n"])

            def wait(self):
                return 0

        with patch.object(installer_gui.subprocess, "Popen", return_value=FakeProcess()) as spawn:
            window.start()
            deadline = time.monotonic() + 5
            while window.running and time.monotonic() < deadline:
                root.update()
                time.sleep(0.01)
            self.assertFalse(window.running, "installer worker did not finish")
            self.assertIn("Sikeres", window.status.get())
            self.assertEqual(spawn.call_args.kwargs["env"]["SC_INSTALLER_GUI"], "1")
            self.assertEqual(spawn.call_args.args[0][0], "bash")
            self.assertEqual(window.install_button.cget("text"), "Alkalmazás indítása")
            with patch.dict(installer_gui.os.environ, {"XDG_DATA_HOME": "/tmp/soundcloud-test"}):
                window.install_button.invoke()
            self.assertEqual(spawn.call_args.args[0],
                             [str(Path("/tmp/soundcloud-test") / "soundcloud-rpc" / "launch-linux.sh")])

    def test_installer_reports_failure_and_allows_retry(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        window = installer_gui.InstallerWindow(root)

        class FailedProcess:
            stdout = iter(["dependency failed\n"])

            def wait(self):
                return 1

        with patch.object(installer_gui.subprocess, "Popen", return_value=FailedProcess()):
            window.start()
            deadline = time.monotonic() + 5
            while window.running and time.monotonic() < deadline:
                root.update()
                time.sleep(0.01)
            self.assertFalse(window.running, "installer worker did not finish")
            self.assertIn("nem sikerült", window.status.get())
            self.assertIn("dependency failed", window.log.get("1.0", "end"))
            self.assertEqual(str(window.install_button.cget("state")), "normal")


if __name__ == "__main__":
    unittest.main()
