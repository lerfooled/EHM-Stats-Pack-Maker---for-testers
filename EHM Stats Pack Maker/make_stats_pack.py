"""
EHM - League Stats Pack Maker (host)
====================================

A deliberately tiny, auditable program for the league host / server.

What it does, and ONLY this:
  1. You pick an EHM save file (.sav).
  2. It reads the save and builds the league stats pack (.ehmpack) to share with GMs.
  3. It verifies the pack holds no hidden data, then writes it. It shows a % while it works.

The pack carries the save's last-game date; the GM companion uses that to tell a newer pack
from an older one (and to advance the AGM "packs followed" count). No unique id is written.

What it does NOT do (by design, so it is easy to audit):
  - No windows that browse or display players, attributes, rosters or scouting.
  - No OCR, no screen capture, no network, no model, no database.
  - It never reads hidden attributes, Current Ability or Potential Ability. The parser
    (ehm_save_reader.py) only reads what any player can see in-game, and before this
    program writes anything it calls ehm_save_reader.check_pack(), which REFUSES to write
    a pack that contains any hidden attribute or any field outside a fixed allow-list.

The entire audit surface is two files: this file and ehm_save_reader.py. This file imports
nothing from the companion app - only the standard library and ehm_save_reader.

Run it with:  python make_stats_pack.py
"""
import os
import re
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import ehm_save_reader as R          # the only project import: the save parser (+ check_pack, save_pack)

BG, PANEL, TEXT, MUT, ACCENT, OK = "#0a1626", "#0e2038", "#eef3fa", "#93a9c6", "#f0a030", "#2f9e44"


class App:
    def __init__(self, root):
        self.root = root
        root.title("EHM - Stats Pack Maker (host)")
        root.configure(bg=BG)
        root.geometry("600x300")
        root.resizable(False, False)

        tk.Label(root, text="League Stats Pack Maker", bg=BG, fg=ACCENT,
                 font=("Segoe UI", 15, "bold")).pack(anchor="w", padx=18, pady=(16, 2))
        tk.Label(root, text="Reads an EHM save and writes a stats pack (.ehmpack) to share with GMs.",
                 bg=BG, fg=TEXT, font=("Segoe UI", 10)).pack(anchor="w", padx=18)
        tk.Label(root, text="Only data visible in-game is read - never hidden attributes, CA or PA.\n"
                            "The pack is checked for hidden data and refused if any is found, before it is written.",
                 bg=BG, fg=MUT, font=("Segoe UI", 9), justify="left").pack(anchor="w", padx=18, pady=(2, 10))

        self.btn = tk.Button(root, text="Choose save and make pack...", command=self.start,
                             bg=ACCENT, fg="#081627", activebackground="#f6b650", relief="flat",
                             font=("Segoe UI", 11, "bold"), padx=14, pady=6)
        self.btn.pack(anchor="w", padx=18)

        self.pb = ttk.Progressbar(root, orient="horizontal", mode="determinate", maximum=100, length=560)
        self.pb.pack(padx=18, pady=(16, 4))
        self.status = tk.Label(root, text="Pick a save to begin.", bg=BG, fg=MUT,
                               font=("Segoe UI", 9), anchor="w", justify="left", wraplength=560)
        self.status.pack(anchor="w", padx=18)
        self.date = tk.Label(root, text="", bg=BG, fg=TEXT, font=("Segoe UI", 10, "bold"), anchor="w")
        self.date.pack(anchor="w", padx=18, pady=(8, 0))

    # ---- progress comes from ehm_save_reader as strings like "45%   Reading signings and trades"
    def on_progress(self, msg):
        m = re.match(r"\s*(\d+)%", msg)
        pct = int(m.group(1)) if m else None
        self.root.after(0, lambda: self._paint(msg, pct))

    def _paint(self, msg, pct):
        if pct is not None:
            self.pb["value"] = pct
        self.status.config(text=msg)

    def start(self):
        sav = filedialog.askopenfilename(title="Choose the EHM save",
                                         filetypes=[("EHM save", "*.sav"), ("All files", "*.*")])
        if not sav:
            return
        out = filedialog.asksaveasfilename(title="Save the stats pack as", defaultextension=".ehmpack",
                                           initialfile=os.path.splitext(os.path.basename(sav))[0] + ".ehmpack",
                                           filetypes=[("League stats pack", "*.ehmpack")])
        if not out:
            return
        self.btn.config(state="disabled")
        self.pb["value"] = 0
        self.date.config(text="")
        self.status.config(text="Reading the save...")
        threading.Thread(target=self._work, args=(sav, out), daemon=True).start()

    def _work(self, sav, out):
        try:
            pack = R.build_pack(sav, progress=self.on_progress)   # read visible data only
            R.check_pack(pack)                                    # REFUSES anything hidden / out of allow-list
            size = R.save_pack(pack, out)                         # gzip write
            date = pack.get("last_game") or "unknown"
            n_box = len(pack.get("games", {}))
            self.root.after(0, lambda: self._done(out, size, date, n_box))
        except Exception as e:
            self.root.after(0, lambda e=e: self._fail(e))

    def _done(self, out, size, date, n_box):
        self.pb["value"] = 100
        self.status.config(text=f"Done - wrote {size / 1e6:.1f} MB to:\n{out}\nShare this file with the GMs.", fg=OK)
        self.date.config(text=f"Save date (last game): {date}      Box scores: {n_box}")
        self.btn.config(state="normal")

    def _fail(self, e):
        self.status.config(text=f"Could not make the pack: {e}", fg="#d9534f")
        self.btn.config(state="normal")
        messagebox.showerror("Stats Pack Maker", f"Could not make the pack:\n{e}")


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
