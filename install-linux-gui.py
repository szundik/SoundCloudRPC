#!/usr/bin/env python3
"""A small graphical frontend for the existing Linux installer."""

import os
from pathlib import Path
import queue
import subprocess
import threading
import tkinter as tk
from tkinter import ttk


class InstallerWindow:
    def __init__(self, root):
        self.root = root
        self.root.title("SoundCloud RPC telepítő")
        self.root.geometry("620x470")
        self.root.minsize(520, 400)
        self.root.configure(bg="#101218")
        self.events = queue.Queue()
        self.running = False
        self.process = None
        self.source = Path(__file__).resolve().parent
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        body = tk.Frame(root, bg="#101218", padx=28, pady=24)
        body.pack(fill="both", expand=True)
        tk.Label(body, text="SOUNDCLOUD RPC", bg="#101218", fg="#ff772f",
                 font=("Sans", 11, "bold")).pack(anchor="w")
        tk.Label(body, text="Telepítés és frissítés", bg="#101218", fg="#ffffff",
                 font=("Sans", 23, "bold")).pack(anchor="w", pady=(8, 8))
        tk.Label(body, text="Telepíti az alkalmazást és előkészíti a Firefox-bővítményt.\n"
                 "Frissítés előtt biztonsági másolatot készít a régi verzióról.",
                 bg="#101218", fg="#b8c2d0", justify="left", anchor="w",
                 font=("Sans", 10)).pack(fill="x")
        self.status = tk.StringVar(value="Készen áll a telepítésre.")
        tk.Label(body, textvariable=self.status, bg="#101218", fg="#ffffff",
                 anchor="w", font=("Sans", 10, "bold")).pack(fill="x", pady=(22, 6))
        self.progress = ttk.Progressbar(body, mode="indeterminate")
        self.progress.pack(fill="x")
        self.log = tk.Text(body, height=8, bg="#1d222c", fg="#cbd5e1",
                           insertbackground="#ffffff", relief="flat", wrap="word")
        self.log.pack(fill="both", expand=True, pady=(16, 16))
        self.log.configure(state="disabled")
        footer = tk.Frame(body, bg="#101218")
        footer.pack(fill="x")
        self.close_button = tk.Button(footer, text="Bezárás", command=self.close,
                                      padx=16, pady=6)
        self.close_button.pack(side="right")
        self.install_button = tk.Button(footer, text="Telepítés / frissítés",
                                        command=self.start, bg="#ff772f", fg="#101218",
                                        activebackground="#ff974e", relief="flat",
                                        padx=16, pady=7, font=("Sans", 10, "bold"))
        self.install_button.pack(side="right", padx=(0, 10))

    def write_log(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.configure(state="disabled")

    def start(self):
        if self.running:
            return
        self.running = True
        self.install_button.configure(state="disabled")
        self.close_button.configure(state="disabled")
        self.status.set("Telepítés folyamatban…")
        self.progress.start(12)
        threading.Thread(target=self._run_installer, daemon=True).start()
        self.root.after(100, self._drain_events)

    def _run_installer(self):
        try:
            env = os.environ.copy()
            env["SC_INSTALLER_GUI"] = "1"
            self.process = subprocess.Popen(
                ["bash", str(self.source / "install-linux.sh")], cwd=str(self.source),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                encoding="utf-8", errors="replace", bufsize=1, env=env,
            )
            for line in self.process.stdout:
                self.events.put(("line", line))
            self.events.put(("done", self.process.wait()))
        except Exception as error:
            self.events.put(("line", str(error) + "\n"))
            self.events.put(("done", 1))

    def _drain_events(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "line":
                    self.write_log(value)
                elif kind == "done":
                    self.running = False
                    self.progress.stop()
                    self.close_button.configure(state="normal")
                    if value == 0:
                        self.status.set("Sikeres telepítés! Az alkalmazás indítható.")
                        self.install_button.configure(text="Alkalmazás indítása",
                                                      command=self.launch_app, state="normal")
                        self.write_log("\nFirefoxban a bővítményt a Bővítmények és témák → "
                                       "fogaskerék → Telepítés fájlból menüben hagyd jóvá.\n")
                    else:
                        self.status.set("A telepítés nem sikerült. A részleteket lásd fent.")
                        self.install_button.configure(state="normal")
                    return
        except queue.Empty:
            pass
        if self.running:
            self.root.after(100, self._drain_events)

    def launch_app(self):
        data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
        launcher = data_home / "soundcloud-rpc" / "launch-linux.sh"
        try:
            subprocess.Popen([str(launcher)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            self.status.set("Az alkalmazás elindult. Ha már futott, indítsd újra a frissítéshez.")
        except OSError as error:
            self.status.set("Az indítás nem sikerült. A részleteket lásd lent.")
            self.write_log(f"\nIndítási hiba: {error}\n")

    def close(self):
        if not self.running:
            self.root.destroy()


if __name__ == "__main__":
    window = tk.Tk()
    InstallerWindow(window)
    window.mainloop()
