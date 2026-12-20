"""
Live "Activity" view for the desktop miner: this computer's CPU, memory and
network, and one row per mining process, like a small task manager.

Everything shown is measured on this computer and stays on it; nothing here is
sent to the pool. It shows how far each process is through its slice, never the
keys themselves: near a find, a visible key would give the prize away in a
screenshot.
"""

import os
import threading
import time
import tkinter as tk
from collections import deque

try:
    import psutil
except ImportError:  # the miner still works without it
    psutil = None

HISTORY = 60   # seconds shown in each graph
FRAME_MS = 100


def fmt_bytes_rate(b):
    for unit in ("B/s", "KB/s", "MB/s"):
        if b < 1000:
            return f"{b:.0f} {unit}" if unit == "B/s" or b >= 100 else f"{b:.1f} {unit}"
        b /= 1000
    return f"{b:.1f} GB/s"


def fmt_mem(b):
    return f"{b / 2**30:.1f} GB" if b >= 2**30 else f"{b / 2**20:.0f} MB"


def worker_counters(ctx, n):
    """Per-process values each worker fills in (see miner.worker)."""
    return {"w_pid": ctx.Array("q", n, lock=False),
            "w_scanned": ctx.Array("q", n, lock=False),
            "w_progress": ctx.Array("d", n, lock=False)}


class Sampler(threading.Thread):
    """Reads system counters once a second, off the window's thread."""

    def __init__(self):
        super().__init__(daemon=True)
        self.lock = threading.Lock()
        self.counters = None
        self.procs = {}
        self.prev_scanned = {}
        self.history = {k: deque(maxlen=HISTORY + 2) for k in ("cpu", "miner_cpu", "mem", "down", "up")}
        self.latest = {}
        self.workers = []
        self.sampled_at = time.monotonic()
        self.ncpu = os.cpu_count() or 1

    def watch(self, counters):
        """Start following a mining session's workers, or None when it stops."""
        with self.lock:
            self.counters = counters
            self.procs, self.prev_scanned, self.workers = {}, {}, []

    @staticmethod
    def _net():
        down = up = 0
        for name, c in psutil.net_io_counters(pernic=True).items():
            if name == "lo" or name.startswith("lo0") or "loopback" in name.lower():
                continue
            down += c.bytes_recv
            up += c.bytes_sent
        return down, up

    def _sample_workers(self, counters, dt):
        rows = []
        for i, pid in enumerate(counters["w_pid"]):
            scanned = counters["w_scanned"][i]
            row = {"pid": pid, "cpu": 0.0, "mem": 0, "alive": False,
                   "rate": max(0, scanned - self.prev_scanned.get(i, scanned)) / dt,
                   "progress": counters["w_progress"][i]}
            self.prev_scanned[i] = scanned
            if pid:
                try:
                    p = self.procs.get(pid)
                    if p is None:
                        p = self.procs[pid] = psutil.Process(pid)
                    row["cpu"] = min(100.0, p.cpu_percent(None))
                    row["mem"] = p.memory_info().rss
                    row["alive"] = True
                except psutil.Error:
                    pass
            rows.append(row)
        return rows

    def run(self):
        psutil.cpu_percent(None)
        last_net, last_t = self._net(), time.monotonic()
        while True:
            time.sleep(1)
            try:
                now = time.monotonic()
                dt = max(now - last_t, 0.001)
                net = self._net()
                # Counters can go backwards when an adapter disappears.
                down = max(0, net[0] - last_net[0]) / dt
                up = max(0, net[1] - last_net[1]) / dt
                last_net, last_t = net, now
                vm = psutil.virtual_memory()
                cpu = psutil.cpu_percent(None)
                with self.lock:
                    rows = self._sample_workers(self.counters, dt) if self.counters else []
                    miner_cpu = min(100.0, sum(r["cpu"] for r in rows) / self.ncpu)
                    self.workers = rows
                    self.latest = {"cpu": cpu, "miner_cpu": miner_cpu, "mem": vm.percent,
                                   "mem_used": vm.total - vm.available, "mem_total": vm.total,
                                   "miner_mem": sum(r["mem"] for r in rows), "down": down, "up": up}
                    for k, h in self.history.items():
                        h.append(self.latest[k])
                    self.sampled_at = now
            except Exception as e:  # noqa - a bad reading must not end the thread
                print(f"activity: {e}", flush=True)

    def snapshot(self):
        with self.lock:
            return (dict(self.latest), {k: list(h) for k, h in self.history.items()},
                    [dict(r) for r in self.workers], self.sampled_at)


class Graph(tk.Frame):
    """A scrolling line graph with a title and current value."""

    def __init__(self, parent, title, colors, fonts, theme, scale, fixed_max=None):
        super().__init__(parent, bg=theme["PANEL"], highlightthickness=1,
                         highlightbackground=theme["EDGE"], padx=14, pady=10)
        self.colors, self.theme, self.fixed_max, self.px = colors, theme, fixed_max, scale
        tk.Label(self, text=title.upper(), bg=theme["PANEL"], fg=theme["FAINT"],
                 font=fonts["label"]).pack(anchor="w")
        self.value = tk.Label(self, text="—", bg=theme["PANEL"], fg=theme["INK"], font=fonts["body"])
        self.value.pack(anchor="w", pady=(2, 0))
        self.canvas = tk.Canvas(self, height=int(64 * scale), width=10, bg=theme["BG"],
                                highlightthickness=0)
        self.canvas.pack(fill="x", pady=(6, 4))
        self.sub = tk.Label(self, text="", bg=theme["PANEL"], fg=theme["MUTED"], font=fonts["small"])
        self.sub.pack(anchor="w")

    def draw(self, series, phase):
        c = self.canvas
        w, h = c.winfo_width(), c.winfo_height()
        c.delete("all")
        step = w / (HISTORY - 1)
        for i in range(1, 4):
            c.create_line(0, h * i / 4, w, h * i / 4, fill=self.theme["EDGE"])
        x = w + step - ((phase + (time.monotonic() // 1)) % 10) * step
        while x > 0:  # grid lines drift left with the data
            c.create_line(x, 0, x, h, fill=self.theme["EDGE"])
            x -= step * 10
        top = self.fixed_max or max([1000.0] + [v for s in series for v in s]) * 1.15
        for s, color in zip(series, self.colors):
            if len(s) < 2:
                continue
            pts = []
            for i, v in enumerate(s):
                pts += [w + step * (1 - phase) - (len(s) - 1 - i) * step,
                        h - 2 - (h - 4) * min(v / top, 1)]
            if s is series[0]:
                c.create_polygon(pts[0], h, *pts, pts[-2], h, fill=self.theme["FILL"], outline="")
            c.create_line(*pts, fill=color, width=max(1, int(2 * self.px)))


class ActivityPanel(tk.Frame):
    COLS = (("PROCESS", 0.0), ("PID", 0.17), ("CPU", 0.28), ("MEMORY", 0.39),
            ("SPEED", 0.52), ("CURRENT SLICE", 0.67))

    def __init__(self, parent, fonts, theme, fmt_rate):
        super().__init__(parent, bg=theme["BG"])
        self.fonts, self.theme, self.fmt_rate = fonts, theme, fmt_rate
        self.px = max(1.0, self.winfo_fpixels("1i") / 96)
        self.pool_ms = None
        self.active = True  # False while another tab covers this one
        self.sampler = None
        if psutil is None:
            tk.Label(self, text="Live activity needs the psutil package: pip install psutil",
                     bg=theme["BG"], fg=theme["MUTED"], font=fonts["body"]).pack(pady=40)
            return
        graphs = tk.Frame(self, bg=theme["BG"])
        graphs.pack(fill="x")
        self.g_cpu = Graph(graphs, "PC usage (CPU)", (theme["BLUE"], theme["GOLD"]), fonts, theme, self.px, 100)
        self.g_mem = Graph(graphs, "Memory", (theme["GOOD"],), fonts, theme, self.px, 100)
        self.g_net = Graph(graphs, "Network speed", (theme["BLUE"], theme["GOLD"]), fonts, theme, self.px)
        for i, g in enumerate((self.g_cpu, self.g_mem, self.g_net)):
            g.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 10, 0))
            graphs.columnconfigure(i, weight=1, uniform="g")

        box = tk.Frame(self, bg=theme["PANEL"], highlightthickness=1, highlightbackground=theme["EDGE"])
        box.pack(fill="both", expand=True, pady=(10, 0))
        self.head = tk.Canvas(box, bg=theme["PANEL"], height=int(26 * self.px), width=10, highlightthickness=0)
        self.head.pack(fill="x")
        shown = min(max(4, (os.cpu_count() or 2) - 1), 6)
        self.table = tk.Canvas(box, bg=theme["PANEL"], height=int(26 * shown * self.px), width=10, highlightthickness=0)
        self.table.pack(fill="both", expand=True)
        for seq, d in (("<Button-4>", -1), ("<Button-5>", 1)):
            self.table.bind(seq, lambda e, d=d: self._scroll(d))
        self.table.bind("<MouseWheel>", lambda e: self._scroll(-1 if e.delta > 0 else 1))

        self.sampler = Sampler()
        self.sampler.start()
        self.after(FRAME_MS, self._frame)

    def watch(self, counters):
        if self.sampler:
            self.sampler.watch(counters)
            self.table.yview_moveto(0)

    def _scroll(self, d):
        if self.table.bbox("all") and self.table.bbox("all")[3] > self.table.winfo_height():
            self.table.yview_scroll(d, "units")

    def _frame(self):
        try:
            if self.active and self.winfo_viewable():  # costs nothing while hidden or minimised
                self.redraw()
        finally:
            self.after(FRAME_MS, self._frame)

    def redraw(self):
        now, hist, rows, at = self.sampler.snapshot()
        if not now:
            return
        phase = min(1.0, time.monotonic() - at)
        self.g_cpu.value.configure(text=f"{now['cpu']:.0f}% in use")
        self.g_cpu.sub.configure(text=f"miner {now['miner_cpu']:.0f}% (gold)")
        self.g_mem.value.configure(text=f"{fmt_mem(now['mem_used'])} of {fmt_mem(now['mem_total'])}")
        self.g_mem.sub.configure(text=f"miner {fmt_mem(now['miner_mem'])}")
        self.g_net.value.configure(text=f"↓ {fmt_bytes_rate(now['down'])}   ↑ {fmt_bytes_rate(now['up'])}")
        ping = f" · pool reply {self.pool_ms:.0f} ms" if self.pool_ms is not None else ""
        self.g_net.sub.configure(text=f"whole PC{ping}")
        self.g_cpu.draw([hist["cpu"], hist["miner_cpu"]], phase)
        self.g_mem.draw([hist["mem"]], phase)
        self.g_net.draw([hist["down"], hist["up"]], phase)
        self._draw_table(rows)

    def _draw_table(self, rows):
        t, f, px = self.theme, self.fonts, self.px
        c, w, pad = self.table, self.table.winfo_width(), 14 * px
        usable = w - 2 * pad
        self.head.delete("all")
        for name, x in self.COLS:
            self.head.create_text(pad + usable * x, 16 * px, text=name, anchor="w",
                                  fill=t["FAINT"], font=f["label"])
        c.delete("all")
        if not rows:
            c.create_text(w / 2, c.winfo_height() / 2, fill=t["MUTED"], font=f["body"],
                          text="Press Start mining to see each mining process here.")
            c.configure(scrollregion=(0, 0, w, c.winfo_height()))
            return
        rh = 26 * px
        if rh * len(rows) > c.winfo_height() + 1:
            self.head.create_text(w - pad, 16 * px, text=f"{len(rows)} running · scroll ↕", anchor="e",
                                  fill=t["MUTED"], font=f["small"])
        for i, r in enumerate(rows):
            y = rh * i + rh / 2
            if i % 2 == 0:
                c.create_rectangle(0, rh * i, w, rh * (i + 1), fill=t["BG"], outline="")
            running = r["alive"] and r["rate"] > 0
            state = t["GOOD"] if running else t["FAINT"]
            c.create_oval(pad, y - 3 * px, pad + 6 * px, y + 3 * px, fill=state, outline="")
            cells = (f"    Miner {i + 1}", str(r["pid"] or "—"), f"{r['cpu']:.0f}%",
                     fmt_mem(r["mem"]), self.fmt_rate(r["rate"]) if running else "waiting")
            for (_, x), text in zip(self.COLS, cells):
                c.create_text(pad + usable * x, y, text=text, anchor="w", font=f["small"],
                              fill=t["INK"] if r["alive"] else t["FAINT"])
            # Filled part = real progress. The moving light means keys are being checked.
            x0, x1 = pad + usable * self.COLS[-1][1], w - pad - 46 * px
            y0, y1 = y - 4 * px, y + 4 * px
            c.create_rectangle(x0, y0, x1, y1, fill=t["EDGE"], outline="")
            c.create_rectangle(x0, y0, x0 + (x1 - x0) * min(1, r["progress"]), y1,
                               fill=t["GOLD_DARK"], outline="")
            if running and x1 > x0:
                size = 26 * px
                head = x0 + ((time.monotonic() * 0.55 + i * 0.13) % 1) * (x1 - x0 + size)
                a, b = max(x0, head - size), min(x1, head)
                if b > a:
                    c.create_rectangle(a, y0, b, y1, fill=t["GOLD"], outline="")
            c.create_text(w - pad, y, text=f"{r['progress'] * 100:.1f}%", anchor="e",
                          fill=t["MUTED"], font=f["small"])
        c.configure(scrollregion=(0, 0, w, max(rh * len(rows), c.winfo_height())),
                    yscrollincrement=int(rh))
