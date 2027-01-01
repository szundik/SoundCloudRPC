"""Run the real graphical installer against an isolated CI data directory."""

import importlib.util
import os
from pathlib import Path
import time
import tkinter as tk

if not os.environ.get("XDG_DATA_HOME"):
    raise SystemExit("XDG_DATA_HOME must point to an isolated test directory")

source = Path(__file__).resolve().parents[1] / "install-linux-gui.py"
spec = importlib.util.spec_from_file_location("installer_gui_smoke", source)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
root = tk.Tk()
root.withdraw()
window = module.InstallerWindow(root)
try:
    window.install_button.invoke()
    deadline = time.monotonic() + 300
    while window.running and time.monotonic() < deadline:
        root.update()
        time.sleep(0.05)
    if window.running:
        if window.process is not None:
            window.process.terminate()
        raise RuntimeError("Graphical installer did not finish in time")
    if "Sikeres" not in window.status.get():
        raise RuntimeError(window.status.get() + "\n" + window.log.get("1.0", "end"))
    if window.install_button.cget("text") != "Alkalmazás indítása":
        raise RuntimeError("Launch button not offered after installation")
    print("Graphical installer completed successfully.")
finally:
    root.destroy()
