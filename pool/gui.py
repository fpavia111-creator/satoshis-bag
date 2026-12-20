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

import activity
import miner
import pool_common as pc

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
THEME = {"BG": BG, "PANEL": PANEL, "EDGE": EDGE, "INK": INK, "MUTED": MUTED, "FAINT": FAINT,
         "GOLD": GOLD, "GOLD_DARK": GOLD_DARK, "BLUE": BLUE, "GOOD": GOOD, "FILL": "#1B1E2B"}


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

        root.title("Satoshi's Bag Miner")
        root.configure(bg=BG)
        root.minsize(760, 600)
        try:
            self.icon = tk.PhotoImage(file=resource("icon-128.png"))
            root.iconphoto(True, self.icon)
            self.logo = tk.PhotoImage(file=resource("icon-56.png"))
        except Exception:  # noqa
            self.logo = None

        self.fonts = self._fonts()
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(200, self.tick)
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

        # Two views in the same space: Activity (live graphs) and Stats (totals)
        tabs = tk.Frame(outer, bg=BG)
        tabs.pack(fill="x", pady=(0, 10))
        views = tk.Frame(outer, bg=BG)
        views.pack(fill="both", expand=True)
        views.rowconfigure(0, weight=1)
        views.columnconfigure(0, weight=1)
        self.activity = activity.ActivityPanel(views, f, THEME, fmt_rate)
        grid = tk.Frame(views, bg=BG)
        self.views = {"Activity": self.activity, "Stats": grid}
        self.tabs = {}
        for name in self.views:
            t = tk.Label(tabs, text=name, bg=BG, cursor="hand2", font=f["button"], pady=4)
            t.pack(side="left", padx=(0, 20))
            t.bind("<Button-1>", lambda e, n=name: self.show_view(n))
            self.tabs[name] = t
            self.views[name].grid(row=0, column=0, sticky="nsew")
        self.show_view("Activity")

        self.c_speed = StatCard(grid, "Speed", f, accent=GOLD)
        self.c_keys = StatCard(grid, "Keys checked", f)
        self.c_shares = StatCard(grid, "Shares accepted", f)
        self.c_bag = StatCard(grid, "BAG earned", f, accent=GOLD)
        self.c_prize = StatCard(grid, "Your share of the 7.1 BTC", f)
        self.c_pool = StatCard(grid, "Pool", f)
        cards = [self.c_speed, self.c_keys, self.c_shares, self.c_bag, self.c_prize, self.c_pool]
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

        # Footer
        foot = tk.Frame(outer, bg=BG)
        foot.pack(fill="x", pady=(16, 0))
        self.log = tk.Label(foot, text="Ready.", bg=BG, fg=MUTED, font=f["small"], anchor="w",
                            justify="left", wraplength=int(700 * self.activity.px))
        self.log.pack(fill="x")
        tk.Label(foot, text="Odds of finding the key are astronomically small. BAG is paid for the work. "
                            "A found key stays on this computer.",
                 bg=BG, fg=FAINT, font=f["small"], anchor="w").pack(fill="x", pady=(4, 0))
        self._check_addr()

    # ---------- helpers ----------

    def show_view(self, name):
        self.activity.active = name == "Activity"
        for n, view in self.views.items():
            if n == name:
                view.tkraise()  # both stay laid out, so the window keeps its size
            self.tabs[n].configure(fg=GOLD if n == name else FAINT)

    def say(self, text, color=MUTED):
        self.log.configure(text=text, fg=color)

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
                         **activity.worker_counters(mp, n)}
        self.stop = mp.Event()
        self.procs = [mp.Process(target=miner.worker,
                                 args=(self.pool_url, payout, 0, 1e9, i, self.counters, self.stop),
                                 daemon=True) for i in range(n)]
        for p in self.procs:
            p.start()
        self.activity.watch(self.counters)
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
        self.activity.watch(None)
        self.mining = False
        self.start_btn.set(text="Start mining", primary=True, enabled=self._addr_ok())
        self.addr_entry.configure(state="normal")
        self.say(message, color)

    def tick(self):
        if self.mining and self.counters:
            now = time.time()
            scanned = self.counters["scanned"].value
            self.rate_hist.append((now, scanned))
            self.rate_hist = [x for x in self.rate_hist if now - x[0] <= 10]
            t0, s0 = self.rate_hist[0]
            rate = (scanned - s0) / (now - t0) if now > t0 else 0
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
        self.root.after(1000, self.tick)

    def _elapsed(self):
        s = int(time.time() - (self.started_at or time.time()))
        return f"in {s // 3600}h {s % 3600 // 60:02d}m {s % 60:02d}s"

    # ---------- pool polling ----------

    def _poll_pool(self):
        while True:
            try:
                t0 = time.monotonic()
                st = miner.rpc(self.pool_url, "/stats", retries=1)
                self.activity.pool_ms = (time.monotonic() - t0) * 1000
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
                self.activity.pool_ms = None
                self.events.put(lambda: self.status.configure(text="●  Pool offline", fg=BAD))
            time.sleep(15)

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
