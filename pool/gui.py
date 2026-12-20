#!/usr/bin/env python3
"""
Satoshi's Bag — desktop miner (window app).

The same mining engine as miner.py, in a window: paste a payout address, press
Start, watch the numbers, and claim BAG with one button. Built with tkinter
(part of Python), so it packages into a single file on Windows, macOS and Linux.

    python3 gui.py

Boundary (unchanged): it only searches the public puzzle #71 keyspace the pool
assigns. If this machine ever finds the key, the key is saved to a local file
and never sent anywhere; the pool only gets a hash commitment.
"""

import json
import multiprocessing as mp
import os
import queue
import sys
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import font as tkfont

import miner
import pool_common as pc

try:  # live CPU / memory / network readings; the app still runs without it
    import psutil
except Exception:  # noqa
    psutil = None

APP_DIR = os.path.join(os.path.expanduser("~"), "SatoshisBag")
PREFS = os.path.join(APP_DIR, "miner.json")

# Night-gallery palette from satoshisbag.com
BG = "#0F0B08"
PANEL = "#17110C"
EDGE = "#2A2017"
INK = "#FBF5E8"
MUTED = "#B3A48E"
FAINT = "#7D6E5B"
GOLD = "#D9A65A"
GOLD_DARK = "#B8873F"
BLUE = "#6684C9"
GOOD = "#7FB77E"
BAD = "#D9705A"


def resource(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "assets", name)


def load_prefs():
    try:
        with open(PREFS, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa
        return {}


def save_prefs(d):
    os.makedirs(APP_DIR, exist_ok=True)
    with open(PREFS, "w", encoding="utf-8") as f:
        json.dump(d, f)


def fmt_int(n):
    return f"{int(n):,}"


def fmt_bytes_rate(b):
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if b < 1024 or unit == "GB/s":
            return f"{b:.0f} {unit}" if unit == "B/s" else f"{b:.1f} {unit}"
        b /= 1024


def fmt_bytes(b):
    for unit in ("B", "KB", "MB", "GB"):
        if b < 1024 or unit == "GB":
            return f"{b:.0f} {unit}" if unit == "B" else f"{b:.1f} {unit}"
        b /= 1024


HISTORY = 60  # seconds shown on the graphs


class Graph(tk.Canvas):
    """A Task Manager style scrolling graph: newest sample on the right."""

    def __init__(self, parent, series, fonts, height=200, fixed_max=None, fmt=str, grid=True, **kw):
        super().__init__(parent, bg=PANEL, height=height, highlightthickness=1,
                         highlightbackground=EDGE, **kw)
        self.series = series  # list of (name, colour)
        self.data = {n: [0.0] * HISTORY for n, _ in series}
        self.fixed_max = fixed_max
        self.fmt = fmt
        self.fonts = fonts
        self.grid_on = grid
        self.shift = 0
        self.bind("<Configure>", lambda e: self.draw())

    def push(self, values):
        for n, _ in self.series:
            d = self.data[n]
            d.append(float(values.get(n, 0) or 0))
            del d[0]
        self.shift = (self.shift + 1) % 10
        self.draw()

    def draw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 10 or h < 10:
            return
        top = max([1e-9] + [max(d) for d in self.data.values()])
        vmax = self.fixed_max or top * 1.15
        if self.grid_on:
            for i in range(1, 4):  # horizontal lines
                y = h * i / 4
                self.create_line(0, y, w, y, fill=EDGE)
            step = w / (HISTORY / 10)  # a vertical line every 10 s, scrolling left
            x = w - (self.shift / 10) * step
            while x > 0:
                self.create_line(x, 0, x, h, fill=EDGE)
                x -= step
        dx = w / (HISTORY - 1)
        for n, colour in self.series:  # first one filled, the rest drawn over it
            pts = []
            for i, v in enumerate(self.data[n]):
                pts += [i * dx, h - 2 - (h - 4) * min(v, vmax) / vmax]
            if n == self.series[0][0]:
                self.create_polygon([0, h] + pts + [w, h], fill=_mix(colour, PANEL, 0.22), outline="")
            self.create_line(pts, fill=colour, width=2 if self.grid_on else 1.5, smooth=False)
        if self.grid_on:
            self.create_text(w - 6, 6, anchor="ne", fill=FAINT, font=self.fonts["small"],
                             text=self.fmt(vmax))
            self.create_text(6, h - 6, anchor="sw", fill=FAINT, font=self.fonts["small"],
                             text=f"{HISTORY} seconds")


def _mix(a, b, t):
    """Blend colour a into colour b by t (0..1); tkinter has no alpha."""
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{int(cb[i] + (ca[i] - cb[i]) * t):02x}" for i in range(3))


class ActivityBar(tk.Canvas):
    """A small moving bar that shows a worker is busy, faster when it hashes faster."""

    def __init__(self, parent, width=110):
        super().__init__(parent, bg=PANEL, width=width, height=10, highlightthickness=0)
        self.pos = 0.0
        self.speed = 0.0

    def step(self):
        self.delete("all")
        w = int(self.cget("width"))
        self.create_rectangle(0, 3, w, 7, fill=EDGE, outline="")
        if self.speed <= 0:
            return
        self.pos = (self.pos + self.speed) % (w + 30)
        x = self.pos - 30
        self.create_rectangle(max(0, x), 2, min(w, x + 30), 8, fill=GOLD, outline="")


def fmt_rate(r):
    if r >= 1e6:
        return f"{r / 1e6:.2f} M/s"
    if r >= 1e3:
        return f"{r / 1e3:.1f} k/s"
    return f"{r:.0f} /s"


class FlatButton(tk.Label):
    """A flat, themed button that looks the same on every OS."""

    def __init__(self, parent, text, command, primary=True, **kw):
        self.primary = primary
        self.command = command
        self.enabled = True
        super().__init__(parent, text=text, cursor="hand2", padx=22, pady=10, **kw)
        self._paint(False)
        self.bind("<Button-1>", lambda e: self.enabled and self.command())
        self.bind("<Enter>", lambda e: self._paint(True))
        self.bind("<Leave>", lambda e: self._paint(False))

    def _paint(self, hover):
        if not self.enabled:
            self.configure(bg=EDGE, fg=FAINT, highlightthickness=0)
        elif self.primary:
            self.configure(bg=GOLD if not hover else "#E6B873", fg="#1A1108",
                           highlightthickness=0)
        else:
            self.configure(bg=PANEL if not hover else "#221910", fg=GOLD,
                           highlightthickness=1, highlightbackground=GOLD_DARK,
                           highlightcolor=GOLD_DARK)

    def set(self, text=None, enabled=None, primary=None):
        if text is not None:
            self.configure(text=text)
        if enabled is not None:
            self.enabled = enabled
            self.configure(cursor="hand2" if enabled else "arrow")
        if primary is not None:
            self.primary = primary
        self._paint(False)


class StatCard(tk.Frame):
    def __init__(self, parent, title, fonts, accent=INK):
        super().__init__(parent, bg=PANEL, highlightthickness=1, highlightbackground=EDGE,
                         padx=16, pady=12)
        tk.Label(self, text=title.upper(), bg=PANEL, fg=FAINT, font=fonts["label"]).pack(anchor="w")
        self.value = tk.Label(self, text="—", bg=PANEL, fg=accent, font=fonts["stat"])
        self.value.pack(anchor="w", pady=(4, 0))
        self.sub = tk.Label(self, text="", bg=PANEL, fg=MUTED, font=fonts["small"])
        self.sub.pack(anchor="w")

    def set(self, value, sub=None):
        self.value.configure(text=value)
        if sub is not None:
            self.sub.configure(text=sub)


class MinerApp:
    def __init__(self, root):
        self.root = root
        self.prefs = load_prefs()
        self.pool_url = miner.DEFAULT_POOL
        self.procs = []
        self.stop = None
        self.counters = None
        self.mining = False
        self.started_at = None
        self.rate_hist = []
        self.pool_info = {}
        self.events = queue.Queue()
        self.log_q = None
        self.ping_ms = None
        self.last_net = None
        self.last_per = []
        self.proc_cache = {}
        self.tab = "overview"

        root.title("Satoshi's Bag Miner")
        root.configure(bg=BG)
        self.px = max(1.0, root.winfo_fpixels("1i") / 96)  # text grows with display scaling
        try:
            self.icon = tk.PhotoImage(file=resource("icon-128.png"))
            root.iconphoto(True, self.icon)
            self.logo = tk.PhotoImage(file=resource("icon-56.png"))
        except Exception:  # noqa
            self.logo = None

        self.fonts = self._fonts()
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        if psutil:
            psutil.cpu_percent(None)
            self.last_net = (time.time(), psutil.net_io_counters())
        self.root.after(200, self.tick)
        self.root.after(100, self.animate)
        threading.Thread(target=self._poll_pool, daemon=True).start()

    # ---------- layout ----------

    def _fonts(self):
        fams = set(tkfont.families(self.root))

        def pick(*names):
            for n in names:
                if n in fams:
                    return n
            return "TkDefaultFont"
        serif = pick("Georgia", "Palatino Linotype", "DejaVu Serif", "Times New Roman")
        sans = pick("Segoe UI", "Helvetica Neue", "SF Pro Text", "DejaVu Sans", "Arial")
        mono = pick("Consolas", "Menlo", "SF Mono", "DejaVu Sans Mono", "Courier New")
        return {
            "title": (serif, 22, "bold"),
            "subtitle": (sans, 10),
            "label": (sans, 8, "bold"),
            "body": (sans, 10),
            "button": (sans, 11, "bold"),
            "stat": (serif, 20, "bold"),
            "small": (sans, 9),
            "mono": (mono, 10),
            "big": (serif, 26, "bold"),
        }

    def _build(self):
        f = self.fonts
        outer = tk.Frame(self.root, bg=BG, padx=24, pady=20)
        outer.pack(fill="both", expand=True)

        # Header
        head = tk.Frame(outer, bg=BG)
        head.pack(fill="x")
        if self.logo:
            tk.Label(head, image=self.logo, bg=BG).pack(side="left", padx=(0, 12))
        titles = tk.Frame(head, bg=BG)
        titles.pack(side="left")
        tk.Label(titles, text="SATOSHI'S BAG", bg=BG, fg=GOLD, font=f["title"]).pack(anchor="w")
        tk.Label(titles, text="Miner  ·  searching Bitcoin puzzle #71", bg=BG, fg=MUTED,
                 font=f["subtitle"]).pack(anchor="w")
        self.status = tk.Label(head, text="●  Connecting…", bg=PANEL, fg=MUTED, font=f["small"],
                               padx=12, pady=6, highlightthickness=1, highlightbackground=EDGE)
        self.status.pack(side="right")

        tk.Frame(outer, bg=EDGE, height=1).pack(fill="x", pady=16)

        # Address + cores
        form = tk.Frame(outer, bg=BG)
        form.pack(fill="x")
        tk.Label(form, text="YOUR BAG PAYOUT ADDRESS", bg=BG, fg=FAINT,
                 font=f["label"]).grid(row=0, column=0, sticky="w")
        tk.Label(form, text="CPU CORES", bg=BG, fg=FAINT,
                 font=f["label"]).grid(row=0, column=1, sticky="w", padx=(16, 0))
        self.addr = tk.StringVar(value=self.prefs.get("payout", ""))
        self.addr_entry = tk.Entry(form, textvariable=self.addr, bg=PANEL, fg=INK,
                                   insertbackground=GOLD, relief="flat", font=f["mono"],
                                   highlightthickness=1, highlightbackground=EDGE,
                                   highlightcolor=GOLD_DARK)
        self.addr_entry.grid(row=1, column=0, sticky="ew", ipady=8, pady=(4, 0))
        ncpu = os.cpu_count() or 2
        self.cores = tk.IntVar(value=min(self.prefs.get("cores", max(1, ncpu - 1)), ncpu))
        cores = tk.Spinbox(form, from_=1, to=ncpu, textvariable=self.cores, width=4,
                           bg=PANEL, fg=INK, buttonbackground=PANEL, relief="flat",
                           font=f["mono"], highlightthickness=1, highlightbackground=EDGE,
                           insertbackground=GOLD, justify="center")
        cores.grid(row=1, column=1, sticky="ns", padx=(16, 0), pady=(4, 0), ipady=6)
        form.columnconfigure(0, weight=1)
        self.addr_hint = tk.Label(form, text="A Runes-aware wallet address, e.g. bc1p… from UniSat or Xverse. "
                                             "No private key is ever needed.",
                                  bg=BG, fg=FAINT, font=f["small"])
        self.addr_hint.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self.addr.trace_add("write", lambda *a: self._check_addr())

        # Buttons
        btns = tk.Frame(outer, bg=BG)
        btns.pack(fill="x", pady=(18, 18))
        self.start_btn = FlatButton(btns, "Start mining", self.toggle, primary=True, font=f["button"])
        self.start_btn.pack(side="left")
        self.claim_btn = FlatButton(btns, "Claim my BAG", self.claim, primary=False, font=f["button"])
        self.claim_btn.pack(side="left", padx=(12, 0))
        link = tk.Label(btns, text="Pool stats ↗", bg=BG, fg=BLUE, cursor="hand2", font=f["body"])
        link.pack(side="right")
        link.bind("<Button-1>", lambda e: webbrowser.open(self.pool_url.rstrip("/") + "/stats"))

        # Tabs, like Task Manager
        tabs = tk.Frame(outer, bg=BG)
        tabs.pack(fill="x")
        self.tab_labels = {}
        for key, name in (("overview", "Overview"), ("performance", "Performance"),
                          ("processes", "Processes")):
            lab = tk.Label(tabs, text=name, bg=BG, fg=MUTED, font=f["button"], padx=14, pady=6,
                           cursor="hand2")
            lab.pack(side="left")
            lab.bind("<Button-1>", lambda e, k=key: self.show_tab(k))
            self.tab_labels[key] = lab
        tk.Frame(outer, bg=EDGE, height=1).pack(fill="x", pady=(0, 12))
        self.body = tk.Frame(outer, bg=BG)
        self.body.pack(fill="both", expand=True)
        self.pages = {"overview": self._build_overview(self.body),
                      "performance": self._build_performance(self.body),
                      "processes": self._build_processes(self.body)}

        # Footer
        foot = tk.Frame(outer, bg=BG)
        foot.pack(side="bottom", fill="x", pady=(16, 0), before=self.body)  # never cut off
        self.log = tk.Label(foot, text="Ready.", bg=BG, fg=MUTED, font=f["small"], anchor="w",
                            justify="left", wraplength=int(700 * self.px))
        self.log.pack(fill="x")
        tk.Label(foot, text="Odds of finding the key are astronomically small. BAG is paid for the work. "
                            "A found key stays on this computer.",
                 bg=BG, fg=FAINT, font=f["small"], anchor="w").pack(fill="x", pady=(4, 0))
        self._check_addr()
        self._fit_window()

    def _fit_window(self):
        """Open big enough for the largest tab at this display scaling, within the screen."""
        need_w = need_h = 0
        for key in self.pages:
            self.show_tab(key)
            self.root.update_idletasks()
            need_w = max(need_w, self.root.winfo_reqwidth())
            need_h = max(need_h, self.root.winfo_reqheight())
        self.show_tab("overview")
        w = min(need_w, self.root.winfo_screenwidth() - int(40 * self.px))
        need_h += int(40 * self.px)  # room for the details and rows that appear while mining
        h = min(need_h, self.root.winfo_screenheight() - int(100 * self.px))
        self.root.minsize(min(w, int(760 * self.px)), min(h, int(600 * self.px)))
        self.root.geometry(f"{w}x{h}")

    def _build_overview(self, parent):
        f = self.fonts
        grid = tk.Frame(parent, bg=BG)
        self.c_speed = StatCard(grid, "Speed", f, accent=GOLD)
        self.c_keys = StatCard(grid, "Keys checked", f)
        self.c_shares = StatCard(grid, "Shares accepted", f)
        self.c_bag = StatCard(grid, "BAG earned", f, accent=GOLD)
        self.c_prize = StatCard(grid, "Your share of the 7.1 BTC", f)
        self.c_pool = StatCard(grid, "Pool", f)
        self.c_cpu = StatCard(grid, "CPU usage", f, accent=BLUE)
        self.c_net = StatCard(grid, "Network", f, accent=BLUE)
        self.c_ping = StatCard(grid, "Pool response", f, accent=BLUE)
        cards = [self.c_speed, self.c_keys, self.c_shares, self.c_bag, self.c_prize, self.c_pool,
                 self.c_cpu, self.c_net, self.c_ping]
        for i, c in enumerate(cards):
            c.grid(row=i // 3, column=i % 3, sticky="nsew", padx=(0 if i % 3 == 0 else 10, 0),
                   pady=(0 if i < 3 else 10, 0))
        for col in range(3):
            grid.columnconfigure(col, weight=1, uniform="c")
        self.c_speed.set("0 /s", "this computer")
        self.c_keys.set("0", "this session")
        self.c_shares.set("0", "this session")
        self.c_bag.set("—", "all sessions, this address")
        self.c_prize.set("—", "if the pool finds the key")
        self.c_pool.set("—", "")
        self.c_cpu.set("—", "whole computer")
        self.c_net.set("—", "")
        self.c_ping.set("—", "time for the pool to answer")
        return grid

    def _build_performance(self, parent):
        f = self.fonts
        page = tk.Frame(parent, bg=BG)
        side = tk.Frame(page, bg=BG, width=int(220 * self.px))
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        main = tk.Frame(page, bg=BG)
        main.pack(side="left", fill="both", expand=True, padx=(14, 0))
        pct = lambda v: f"{v:.0f}%"  # noqa
        self.perf = {
            "cpu": ("CPU", [("total", BLUE), ("miner", GOLD)], 100, pct,
                    "Blue: whole computer.  Gold: this miner."),
            "speed": ("Hash speed", [("rate", GOLD)], None, fmt_rate,
                      "Keys checked per second on this computer."),
            "net": ("Network", [("down", GOLD), ("up", BLUE)], None, fmt_bytes_rate,
                    "Gold: download.  Blue: upload.  Whole computer."),
            "mem": ("Memory", [("used", BLUE)], 100, pct, "Memory in use on this computer."),
        }
        self.side_items = {}
        self.big = {}
        for key, (title, series, fixed, fmt, note) in self.perf.items():
            item = tk.Frame(side, bg=PANEL, highlightthickness=1, highlightbackground=EDGE,
                            cursor="hand2", padx=8, pady=8)
            item.pack(fill="x", pady=(0, 8))
            spark = Graph(item, series, f, height=int(32 * self.px), fixed_max=fixed, grid=False,
                          width=int(56 * self.px))
            spark.configure(highlightthickness=0, bg=BG)
            spark.pack(side="left")
            txt = tk.Frame(item, bg=PANEL)
            txt.pack(side="left", padx=(10, 0))
            tk.Label(txt, text=title, bg=PANEL, fg=INK, font=f["body"]).pack(anchor="w")
            val = tk.Label(txt, text="—", bg=PANEL, fg=MUTED, font=f["small"])
            val.pack(anchor="w")
            for wdg in (item, spark, txt, val) + tuple(txt.winfo_children()):
                wdg.bind("<Button-1>", lambda e, k=key: self.show_perf(k))
            self.side_items[key] = (item, spark, val)

            frame = tk.Frame(main, bg=BG)
            head = tk.Frame(frame, bg=BG)
            head.pack(fill="x")
            tk.Label(head, text=title, bg=BG, fg=INK, font=f["title"]).pack(side="left")
            big_val = tk.Label(head, text="—", bg=BG, fg=GOLD, font=f["stat"])
            big_val.pack(side="right")
            g = Graph(frame, series, f, height=int(150 * self.px), fixed_max=fixed, fmt=fmt)
            g.pack(fill="both", expand=True, pady=(8, 6))
            tk.Label(frame, text=note, bg=BG, fg=FAINT, font=f["small"]).pack(anchor="w")
            detail = tk.Label(frame, text="", bg=BG, fg=MUTED, font=f["mono"], justify="left")
            detail.pack(anchor="w", pady=(8, 0))
            self.big[key] = (frame, g, big_val, detail)
        self.perf_sel = None
        self.show_perf("cpu")
        return page

    def _build_processes(self, parent):
        f = self.fonts
        page = tk.Frame(parent, bg=BG)
        table = tk.Frame(page, bg=PANEL, highlightthickness=1, highlightbackground=EDGE,
                         padx=12, pady=10)
        table.pack(fill="x")
        self.cols = ("Name", "PID", "Status", "CPU", "Memory", "Speed", "Keys checked", "Activity")
        for c, name in enumerate(self.cols):
            tk.Label(table, text=name.upper(), bg=PANEL, fg=FAINT, font=f["label"],
                     anchor="w").grid(row=0, column=c, sticky="w", padx=(0, 14), pady=(0, 6))
        table.columnconfigure(0, weight=1)
        self.table = table
        self.rows = []
        self.no_rows = tk.Label(table, text="No workers running. Press Start mining.", bg=PANEL,
                                fg=MUTED, font=f["body"], anchor="w")
        self.no_rows.grid(row=1, column=0, columnspan=len(self.cols), sticky="w")

        tk.Label(page, text="ACTIVITY", bg=BG, fg=FAINT, font=f["label"]).pack(anchor="w", pady=(14, 4))
        logf = tk.Frame(page, bg=PANEL, highlightthickness=1, highlightbackground=EDGE)
        logf.pack(fill="both", expand=True)
        self.logbox = tk.Text(logf, bg=PANEL, fg=MUTED, font=f["mono"], relief="flat", height=8,
                              padx=10, pady=8, wrap="none", state="disabled", cursor="arrow",
                              highlightthickness=0, insertbackground=PANEL)
        sb = tk.Scrollbar(logf, command=self.logbox.yview, bg=PANEL, troughcolor=PANEL,
                          relief="flat", bd=0, width=10)
        self.logbox.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.logbox.pack(side="left", fill="both", expand=True)
        self.logbox.tag_configure("time", foreground=FAINT)
        self.logbox.tag_configure("who", foreground=GOLD)
        self.logbox.tag_configure("app", foreground=BLUE)
        self.add_log("app", "Miner app opened.")
        return page

    def _make_rows(self, n):
        f = self.fonts
        for r in self.rows:
            for w in r["cells"]:
                w.destroy()
        self.rows = []
        self.no_rows.grid_remove()
        for i in range(n):
            cells = []
            for c in range(len(self.cols) - 1):
                lab = tk.Label(self.table, text="", bg=PANEL, fg=INK if c == 0 else MUTED,
                               font=f["mono"] if c else f["body"], anchor="w")
                lab.grid(row=i + 1, column=c, sticky="w", padx=(0, 14), pady=2)
                cells.append(lab)
            bar = ActivityBar(self.table, int(90 * self.px))
            bar.grid(row=i + 1, column=len(self.cols) - 1, sticky="w", pady=2)
            cells.append(bar)
            cells[0].configure(text=f"Worker {i + 1}")
            self.rows.append({"cells": cells, "bar": bar})

    def show_tab(self, key):
        self.tab = key
        for k, page in self.pages.items():
            page.pack_forget()
        self.pages[key].pack(fill="both", expand=True)
        for k, lab in self.tab_labels.items():
            lab.configure(fg=GOLD if k == key else MUTED,
                          bg=PANEL if k == key else BG)
        if key == "processes":
            self.root.after_idle(lambda: self.logbox.see("end"))

    def show_perf(self, key):
        self.perf_sel = key
        for k, (frame, *_rest) in self.big.items():
            frame.pack_forget()
        self.big[key][0].pack(fill="both", expand=True)
        for k, (item, spark, val) in self.side_items.items():
            on = k == key
            item.configure(highlightbackground=GOLD_DARK if on else EDGE)

    def add_log(self, who, text):
        box = self.logbox
        box.configure(state="normal")
        at_end = (not box.winfo_viewable()) or box.yview()[1] >= 0.999
        box.insert("end", time.strftime("%H:%M:%S  "), "time")
        box.insert("end", f"{who:<9}", "app" if who == "app" else "who")
        box.insert("end", text + "\n")
        lines = int(box.index("end-1c").split(".")[0])
        if lines > 600:
            box.delete("1.0", f"{lines - 500}.0")
        if at_end:
            box.see("end")
        box.configure(state="disabled")

    def animate(self):
        if self.tab == "processes":
            for r in self.rows:
                r["bar"].step()
        self.root.after(60, self.animate)

    # ---------- helpers ----------

    def say(self, text, color=MUTED):
        self.log.configure(text=text, fg=color)
        if hasattr(self, "logbox"):
            self.add_log("app", text)

    def _addr_ok(self):
        a = self.addr.get().strip()
        return bool(a) and pc.valid_address(a, "mainnet")

    def _check_addr(self):
        a = self.addr.get().strip()
        if not a:
            self.addr_entry.configure(highlightbackground=EDGE)
        else:
            self.addr_entry.configure(highlightbackground=GOOD if self._addr_ok() else BAD)
        if not self.mining:
            self.start_btn.set(enabled=self._addr_ok())
        self.claim_btn.set(enabled=self._addr_ok())

    # ---------- mining ----------

    def toggle(self):
        if self.mining:
            self.stop_mining("Stopped.")
        else:
            self.start_mining()

    def start_mining(self):
        payout = self.addr.get().strip()
        if not self._addr_ok():
            self.say("That doesn't look like a valid Bitcoin address.", BAD)
            return
        n = max(1, min(int(self.cores.get() or 1), os.cpu_count() or 1))
        save_prefs({"payout": payout, "cores": n})
        os.makedirs(APP_DIR, exist_ok=True)
        os.chdir(APP_DIR)  # where a found key would be saved
        self.counters = {"scanned": mp.Value("q", 0), "shares": mp.Value("q", 0),
                         "hit": mp.Value("i", 0), "error": mp.Value("i", 0),
                         "per": mp.Array("q", n, lock=False), "log": mp.Queue(2000)}
        self.log_q = self.counters["log"]
        self.last_per = [(time.time(), 0)] * n
        self.proc_cache = {}
        self.stop = mp.Event()
        self.procs = [mp.Process(target=miner.worker,
                                 args=(self.pool_url, payout, 0, 1e9, i, self.counters, self.stop),
                                 daemon=True) for i in range(n)]
        for p in self.procs:
            p.start()
        self._make_rows(n)
        self.mining = True
        self.started_at = time.time()
        self.rate_hist = [(time.time(), 0)]
        self.start_btn.set(text="Stop mining", primary=False)
        self.addr_entry.configure(state="disabled", disabledbackground=PANEL,
                                  disabledforeground=MUTED)
        self.say(f"Mining on {n} core(s). Shares are sent to the pool every few seconds.", INK)

    def stop_mining(self, message, color=MUTED):
        if self.stop is not None:
            self.stop.set()
        procs, self.procs = self.procs, []
        threading.Thread(target=lambda: [p.join(timeout=10) for p in procs], daemon=True).start()
        self.mining = False
        self.start_btn.set(text="Start mining", primary=True, enabled=self._addr_ok())
        self.addr_entry.configure(state="normal")
        self.say(message, color)

    def sample_system(self, rate):
        now = time.time()
        cpu = mem = down = up = None
        miner_cpu = 0.0
        miner_mem = 0
        if psutil:
            cpu = psutil.cpu_percent(None)
            vm = psutil.virtual_memory()
            mem = vm.percent
            net = psutil.net_io_counters()
            t0, n0 = self.last_net
            dt = max(now - t0, 1e-3)
            down = max(0, net.bytes_recv - n0.bytes_recv) / dt
            up = max(0, net.bytes_sent - n0.bytes_sent) / dt
            self.last_net = (now, net)
            ncpu = psutil.cpu_count() or 1
            for p in self.procs:
                pr = self.proc_cache.get(p.pid)
                try:
                    if pr is None and p.pid:
                        pr = self.proc_cache[p.pid] = psutil.Process(p.pid)
                        pr.cpu_percent(None)
                    if pr is not None:
                        c = pr.cpu_percent(None)
                        m = pr.memory_info().rss
                        miner_cpu += c / ncpu
                        miner_mem += m
                        self.proc_cache[(p.pid, "last")] = (c, m)
                except Exception:  # noqa
                    pass
            try:
                miner_mem += psutil.Process().memory_info().rss
            except Exception:  # noqa
                pass

        # Overview cards
        if cpu is not None:
            self.c_cpu.set(f"{cpu:.0f}%", f"miner {miner_cpu:.0f}% · memory {mem:.0f}%")
            self.c_net.set(f"↓ {fmt_bytes_rate(down)}", f"↑ {fmt_bytes_rate(up)} · whole computer")
        else:
            self.c_cpu.set("—", "install psutil for live readings")
            self.c_net.set("—", "")
        if self.ping_ms is not None:
            self.c_ping.set(f"{self.ping_ms:.0f} ms", "time for the pool to answer")

        # Graphs
        vals = {"cpu": {"total": cpu or 0, "miner": miner_cpu},
                "speed": {"rate": rate},
                "net": {"down": down or 0, "up": up or 0},
                "mem": {"used": mem or 0}}
        texts = {"cpu": f"{(cpu or 0):.0f}%", "speed": fmt_rate(rate),
                 "net": f"↓{fmt_bytes_rate(down or 0)}  ↑{fmt_bytes_rate(up or 0)}",
                 "mem": f"{(mem or 0):.0f}%"}
        for k in self.perf:
            item, spark, val = self.side_items[k]
            spark.push(vals[k])
            val.configure(text=texts[k])
            frame, g, big_val, detail = self.big[k]
            g.push(vals[k])
            big_val.configure(text=texts[k])
        ncores = os.cpu_count() or 1
        workers = len(self.procs)
        self.big["cpu"][3].configure(text=(
            f"Cores on this computer  {ncores}\nMining workers          {workers}\n"
            f"Miner CPU               {miner_cpu:.0f}%"))
        self.big["speed"][3].configure(text=(
            f"Keys this session       {fmt_int(self.counters['scanned'].value) if self.counters else 0}\n"
            f"Shares this session     {fmt_int(self.counters['shares'].value) if self.counters else 0}\n"
            f"Running for             {self._elapsed()[3:] if self.mining else '—'}"))
        ping = f"{self.ping_ms:.0f} ms" if self.ping_ms is not None else "—"
        self.big["net"][3].configure(text=(
            f"Pool                    {self.pool_url}\nPool response           {ping}"))
        if psutil:
            vm = psutil.virtual_memory()
            self.big["mem"][3].configure(text=(
                f"In use                  {fmt_bytes(vm.used)} of {fmt_bytes(vm.total)}\n"
                f"Used by this miner      {fmt_bytes(miner_mem)}"))

        # Process rows
        if self.rows:
            per = self.counters["per"] if self.counters else None
            for i, r in enumerate(self.rows):
                p = self.procs[i] if i < len(self.procs) else None
                cells = r["cells"]
                alive = p is not None and p.is_alive()
                done = per[i] if per is not None else 0
                t0, d0 = self.last_per[i] if i < len(self.last_per) else (now, done)
                wr = (done - d0) / max(now - t0, 1e-3)
                if i < len(self.last_per):
                    self.last_per[i] = (now, done)
                c, m = self.proc_cache.get((p.pid, "last"), (0, 0)) if p else (0, 0)
                cells[1].configure(text=str(p.pid) if p and p.pid else "—")
                cells[2].configure(text="Mining" if alive else "Stopped",
                                   fg=GOOD if alive else FAINT)
                cells[3].configure(text=f"{c / max(1, ncores):.0f}%" if alive else "0%")
                cells[4].configure(text=fmt_bytes(m) if alive else "—")
                cells[5].configure(text=fmt_rate(wr) if alive else "—")
                cells[6].configure(text=fmt_int(done))
                r["bar"].speed = min(9.0, 1.5 + wr / 4000) if alive and wr > 0 else (0.8 if alive else 0)

    def drain_log(self):
        q = self.log_q
        if q is None:
            return
        for _ in range(200):
            try:
                t, wid, text = q.get_nowait()
            except Exception:  # noqa
                break
            self.add_log(f"worker {wid + 1}", text)

    def tick(self):
        rate = 0.0
        self.drain_log()
        if self.mining and self.counters:
            now = time.time()
            scanned = self.counters["scanned"].value
            self.rate_hist.append((now, scanned))
            self.rate_hist = [x for x in self.rate_hist if now - x[0] <= 10]
            t0, s0 = self.rate_hist[0]
            rate = (scanned - s0) / (now - t0) if now > t0 else 0
            if not self.counters["shares"].value and not scanned:
                rate = 0.0
            self.c_speed.set(fmt_rate(rate), "this computer")
            self.c_keys.set(fmt_int(scanned), self._elapsed())
            self.c_shares.set(fmt_int(self.counters["shares"].value), "this session")
            if self.counters["hit"].value:
                self.stop_mining("Puzzle key found on this computer.", GOLD)
                self.show_hit()
            elif self.counters["error"].value == 1:
                self.stop_mining("The pool refused this address.", BAD)
            elif self.counters["error"].value == 2:
                self.stop_mining("Lost contact with the pool. Check your internet and press Start.", BAD)
            elif not any(p.is_alive() for p in self.procs):
                self.stop_mining("Mining stopped.")
        while not self.events.empty():
            self.events.get()()
        try:
            self.sample_system(rate if self.mining else 0.0)
        except Exception as e:  # noqa  (a reading must never stop the miner)
            self.log.configure(text=f"Readings paused: {e}")
        self.root.after(1000, self.tick)

    def _elapsed(self):
        s = int(time.time() - (self.started_at or time.time()))
        return f"in {s // 3600}h {s % 3600 // 60:02d}m {s % 60:02d}s"

    # ---------- pool polling ----------

    def _poll_pool(self):
        while True:
            try:
                t0 = time.time()
                st = miner.rpc(self.pool_url, "/stats", retries=1)
                self.ping_ms = (time.time() - t0) * 1000
                addr = self.addr.get().strip()
                mine = None
                prize = None
                if self._addr_ok():
                    led = miner.rpc(self.pool_url, "/ledger", retries=1).get("ledger", [])
                    mine = next((r for r in led if r["payout_address"] == addr), None)
                    split = miner.rpc(self.pool_url, "/prize-split", retries=1)
                    prize = next((r for r in split.get("split", []) if r["payout_address"] == addr), None)
                self.events.put(lambda st=st, mine=mine, prize=prize: self._show_pool(st, mine, prize))
            except Exception:  # noqa
                self.events.put(lambda: self.status.configure(text="●  Pool offline", fg=BAD))
            time.sleep(10)

    def _show_pool(self, st, mine, prize):
        self.pool_info = st
        self.status.configure(text="●  Connected", fg=GOOD)
        self.c_pool.set(f"{st.get('active_miners_last_hour', 0)} workers",
                        f"{fmt_int(st.get('total_shares', 0))} shares · {st.get('miners', 0)} addresses")
        if mine:
            self.c_bag.set(fmt_int(mine["bag_owed"]), "all sessions, this address")
        elif self._addr_ok():
            self.c_bag.set("0", "all sessions, this address")
        if prize:
            self.c_prize.set(f"{prize['work_fraction'] * 100:.2f}%",
                             f"≈ {prize['prize_sats'] / 1e8:.4f} BTC if found")
        elif self._addr_ok():
            self.c_prize.set("0%", "if the pool finds the key")

    # ---------- claim ----------

    def claim(self):
        if not self._addr_ok():
            return
        addr = self.addr.get().strip()
        self.say("Asking the pool for your claim…")

        def work():
            try:
                c = miner.rpc(self.pool_url, "/claim", {"payout_address": addr}, retries=2)
            except Exception as e:  # noqa
                c = {"error": str(e)}
            self.events.put(lambda: self._show_claim(c))
        threading.Thread(target=work, daemon=True).start()

    def _copy(self, text, what):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.say(f"Copied the {what}.", GOOD)

    def _show_claim(self, c):
        f = self.fonts
        if "pay_to" not in c:
            err = c.get("error", "unknown error")
            if "no mining" in err:
                err = "This address hasn't mined yet. Mine for a while first, then claim."
            self.say(f"Claim: {err}", BAD)
            return
        self.say("Claim ready. Send the exact amount shown.", INK)
        w = tk.Toplevel(self.root, bg=BG, padx=24, pady=20)
        w.title("Claim your BAG")
        w.transient(self.root)
        w.resizable(False, False)
        tk.Label(w, text="CLAIM YOUR BAG", bg=BG, fg=GOLD, font=f["title"]).pack(anchor="w")
        tk.Label(w, text="Send exactly this amount, in one payment, from any Bitcoin wallet:",
                 bg=BG, fg=MUTED, font=f["body"]).pack(anchor="w", pady=(8, 10))

        box = tk.Frame(w, bg=PANEL, padx=16, pady=14, highlightthickness=1, highlightbackground=EDGE)
        box.pack(fill="x")
        tk.Label(box, text="AMOUNT", bg=PANEL, fg=FAINT, font=f["label"]).grid(row=0, column=0, sticky="w")
        tk.Label(box, text=f"{c['amount_btc']} BTC", bg=PANEL, fg=GOLD,
                 font=f["big"]).grid(row=1, column=0, sticky="w")
        tk.Label(box, text=f"{c['amount_sats']:,} sats", bg=PANEL, fg=MUTED,
                 font=f["small"]).grid(row=2, column=0, sticky="w")
        FlatButton(box, "Copy", lambda: self._copy(c["amount_btc"], "amount"), primary=False,
                   font=f["body"]).grid(row=1, column=1, padx=(16, 0))
        tk.Label(box, text="TO", bg=PANEL, fg=FAINT, font=f["label"]).grid(row=3, column=0, sticky="w",
                                                                         pady=(12, 0))
        tk.Label(box, text=c["pay_to"], bg=PANEL, fg=INK, font=f["mono"],
                 wraplength=420, justify="left").grid(row=4, column=0, sticky="w")
        FlatButton(box, "Copy", lambda: self._copy(c["pay_to"], "address"), primary=False,
                   font=f["body"]).grid(row=4, column=1, padx=(16, 0))

        tk.Label(w, text=("The exact amount is how the pool recognises your payment. It covers the cost "
                          "of sending your BAG (the rune output and network fee). Once it confirms, "
                          "everything this address has earned goes out in the next weekly payout."),
                 bg=BG, fg=MUTED, font=f["small"], wraplength=480, justify="left").pack(anchor="w", pady=(12, 0))
        hrs = max(0, int((c["expires"] - time.time()) // 3600))
        tk.Label(w, text=f"This claim stays open for about {hrs} hours.", bg=BG, fg=FAINT,
                 font=f["small"]).pack(anchor="w", pady=(6, 0))
        row = tk.Frame(w, bg=BG)
        row.pack(fill="x", pady=(16, 0))
        status_url = f"{self.pool_url.rstrip('/')}/claim-status?address={c['payout_address']}"
        FlatButton(row, "Check status", lambda: webbrowser.open(status_url), primary=False,
                   font=f["body"]).pack(side="left")
        FlatButton(row, "Done", w.destroy, primary=True, font=f["body"]).pack(side="right")

    def show_hit(self):
        f = self.fonts
        w = tk.Toplevel(self.root, bg=BG, padx=24, pady=20)
        w.title("Puzzle key found")
        w.transient(self.root)
        tk.Label(w, text="PUZZLE KEY FOUND", bg=BG, fg=GOLD, font=f["title"]).pack(anchor="w")
        tk.Label(w, text=(f"This computer found the puzzle #71 key. It was saved to a file in\n{APP_DIR}\n\n"
                          "The key was NOT sent anywhere. Keep that file private, tell no one the key, "
                          "and contact the pool operator. The pool's prize split is now frozen."),
                 bg=BG, fg=INK, font=f["body"], justify="left", wraplength=480).pack(anchor="w", pady=(10, 0))
        FlatButton(w, "Open folder", lambda: webbrowser.open("file://" + APP_DIR), primary=False,
                   font=f["body"]).pack(anchor="w", pady=(16, 0))

    def on_close(self):
        if self.mining:
            self.stop_mining("Stopping…")
        self.root.after(300, self.root.destroy)


def main():
    if sys.platform == "win32":
        try:  # crisp text on high-DPI screens
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa
            pass
    root = tk.Tk()
    MinerApp(root)
    root.mainloop()


if __name__ == "__main__":
    mp.freeze_support()
    main()
