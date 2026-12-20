# -*- encoding=utf8 -*-
"""
Hay Day wheat bot  -  Airtest edition  (v2.0)
Runs on the PC in AirtestIDE (or plain Python with `pip install airtest`)
and drives LDPlayer over adb.  It sees the game through screenshots,
finds objects with image templates (tpl/ folder) and colour masks, and
only ever taps things it has positively recognised.

Loop:  zoom out -> harvest all ripe wheat -> replant every empty field
       -> sell wheat at 1 coin (+ free advert) when there is spare stock
          or the silo is full.  Never taps diamond / speed-up / "+" buttons.
"""
__author__ = "FarmBot"
VERSION = "5.63"

import os, sys, time, json, random, shutil, faulthandler
if sys.stdout is None or sys.stderr is None:       # started with pythonw (no window): write output to a file
    _con = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bot_console.txt"),
                "w", buffering=1, encoding="utf-8", errors="replace")
    sys.stdout = sys.stderr = _con
import numpy as np
import cv2
from airtest.core.api import auto_setup, connect_device, G, sleep

# ----------------------------------------------------------------- settings
DEVICE        = "Android:///127.0.0.1:5555?touch_method=ADBTOUCH"   # LDPlayer 9
KEEP_IN_SILO  = 18       # keep at most this many wheat in the silo - everything above it is sold
SELL_QTY      = 10       # wheat per crate
START_WHEAT   = 30       # rough wheat count when the bot starts (it tracks from here)
LOOP_PAUSE    = 1.0      # seconds between cycles when nothing to do
VISITOR_DEALS = True      # visitors: wheat/bread -> give (or let them wait), anything else -> send away
VISITOR_MIN_COINS = 50    # ...at least this many coins
RESTART_ON_START = True   # restart Hay Day every time the bot starts
STUCK_MINUTES = 6         # restart Hay Day if nothing was harvested/planted/sold for this long
HAYDAY_PKG    = "com.supercell.hayday"
DEBUG_SHOTS   = True     # save shop-step screenshots to ../log_shots
PLACE_ADVERT  = True     # place the free advert after listing (never the diamond one)
MAKE_BREAD    = True     # bake bread from spare wheat in the bakery and sell it at the highest price
DAIRY         = False    # feed crops -> cow feed -> milk -> cream. Its places are measured on ONE farm,
                         # so it is off unless a file "dairy.on" lies next to run_bot.bat (or DAIRY=on in settings.txt)
BREAD_SELL_MIN = 2       # put bread in the shop once this many loaves were collected
BREAD_MAX_CRATES = 3     # never fill more shop crates than this with bread (wheat needs the rest)
CREAM_KEEP    = 6        # cream kept in the barn for visitors and truck orders - what is above it is sold
CREAM_CRATE_MIN = 4      # ...once at least this many are above it (one crate, highest price)

ANDROID_HOME = os.environ.get("HDBOT_HOME")   # set when the bot runs inside the Android app (APK)
if ANDROID_HOME:                           # inside the emulator: files live in the app's own folder
    PARENT = ANDROID_HOME
    HERE = os.path.join(PARENT, "hayday_bot.air")
    RES = HERE
elif getattr(sys, "frozen", False):        # running as the built .exe
    HERE = os.path.dirname(sys.executable)   # writable files sit next to the exe
    PARENT = HERE
    RES = getattr(sys, "_MEIPASS", HERE)     # templates are bundled inside the exe
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
    PARENT = os.path.dirname(HERE)
    RES = HERE
TPL_DIR = os.path.join(RES, "tpl")
if os.path.exists(os.path.join(PARENT, "dairy.on")):
    DAIRY = True
STATE_FILE = os.path.join(HERE, "state.json")
SETTINGS_FILE = os.path.join(PARENT, "settings.txt")   # colorful UI writes this; bot reads it
_settings_mtime = 0


def load_settings(first=False):
    """Read settings.txt (made by the settings UI) and apply it live. Called at start and every loop;
    only re-reads when the file changes. Unknown or bad lines are ignored."""
    global _settings_mtime
    try:
        m = os.path.getmtime(SETTINGS_FILE)
    except OSError:
        return
    if m == _settings_mtime and not first:
        return
    _settings_mtime = m
    ints = ("KEEP_IN_SILO", "SELL_QTY", "VISITOR_MIN_COINS", "DRAG_SPEED", "PROBE_EVERY", "BREAD_SELL_MIN", "BREAD_MAX_CRATES", "CREAM_KEEP", "CREAM_CRATE_MIN")
    bools = ("VISITOR_DEALS", "RESTART_ON_START", "DEBUG_SHOTS", "PLACE_ADVERT", "MAKE_BREAD", "DAIRY")
    changed = []
    try:
        for line in open(SETTINGS_FILE, encoding="utf-8"):
            line = line.split("#", 1)[0].strip()
            if "=" not in line:
                continue
            k, v = [x.strip() for x in line.split("=", 1)]
            if k in ints:
                globals()[k] = int(float(v)); changed.append("%s=%s" % (k, int(float(v))))
            elif k in bools:
                globals()[k] = v.lower() in ("on", "true", "1", "yes"); changed.append("%s=%s" % (k, globals()[k]))
    except Exception as e:
        log("settings.txt problem:", e); return
    if changed:
        log("settings loaded:", ", ".join(changed))

auto_setup(__file__)
def _find_adb():
    # 1) a path written in adb_path.txt next to the bot, 2) common LDPlayer/emulator spots, 3) "adb" on PATH
    cfg = os.path.join(PARENT, "adb_path.txt")
    if os.path.exists(cfg):
        t = open(cfg, encoding="utf-8").read().strip().strip('"')
        if t and os.path.exists(t):
            return t
    guesses = [
        r"C:\LDPlayer\LDPlayer9\adb.exe", r"C:\LDPlayer\LDPlayer64\adb.exe",
        r"C:\ChangZhi\LDPlayer9\adb.exe", r"D:\LDPlayer\LDPlayer9\adb.exe",
        r"C:\Program Files\LDPlayer\LDPlayer9\adb.exe",
        r"C:\Program Files (x86)\LDPlayer\LDPlayer9\adb.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"),
    ]
    for g in guesses:
        if os.path.exists(g):
            return g
    return "adb"   # hope it is on PATH


ADB_EXE = _find_adb()
open(os.path.join(PARENT, "bot.pid"), "w").write(str(os.getpid()))
try:
    connect_device(DEVICE)
except Exception:
    connect_device("Android:///emulator-5554?touch_method=ADBTOUCH")
dev = G.DEVICE


# ----------------------------------------------------------------- own touch engine
# Airtest's MaxTouch client kept dropping its connection after LDPlayer restarts
# (every tap/pinch was silently lost). We drive the same MaxTouch server ourselves:
# one socket, multi-touch, re-started automatically when it dies.
import socket as _socket
import subprocess as _sp
import threading as _th

_NOWIN = 0x08000000 if os.name == "nt" else 0   # CREATE_NO_WINDOW: no flashing cmd windows


class Touch(object):
    def __init__(self):
        self.sock = None
        self.proc = None
        self.port = None
        self.w, self.h = 960.0, 540.0
        self.lock = _th.RLock()

    def _adb(self):
        return [ADB_EXE if os.path.exists(ADB_EXE) else "adb", "-s", dev.serialno]

    def _size(self):
        try:
            w, h = dev.get_current_resolution()
            self.w, self.h = float(max(w, h)), float(min(w, h))
        except Exception:
            pass

    def stop(self):
        try:
            if self.sock:
                self.sock.close()
        except Exception:
            pass
        self.sock = None
        try:
            if self.proc:
                self.proc.kill()
        except Exception:
            pass
        self.proc = None
        if self.port and not ANDROID_HOME:
            try:
                _sp.run(self._adb() + ["forward", "--remove", "tcp:%d" % self.port], timeout=10, creationflags=_NOWIN,
                        stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)
            except Exception:
                pass
        self.port = None

    def _start_android(self):
        """Inside the emulator (APK): the same MaxTouch server, started with root instead of adb,
        and reached through its local socket directly."""
        try:
            _sp.run(["su", "-c", "pkill -f hdtouch_ ; true"], timeout=10, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)
        except Exception:
            pass
        name = "hdtouch_%d" % (os.getpid() % 100000)
        self.proc = _sp.Popen(["su", "-c", "app_process -Djava.class.path=/data/local/tmp/maxpresent.jar "
                               "/data/local/tmp com.netease.maxpresent.MaxPresent socket " + name],
                              stdout=_sp.PIPE, stderr=_sp.STDOUT)
        ready = _th.Event()

        def _rd(p=self.proc):
            for line in p.stdout:
                if b"Start local socket" in line:
                    ready.set()
        _th.Thread(target=_rd, daemon=True).start()
        ready.wait(10)
        time.sleep(0.3)
        c = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        c.settimeout(5)
        c.connect("\0" + name)
        self.sock = c
        now = time.time()
        self.starts = [t for t in getattr(self, "starts", []) if now - t < 60] + [now]
        if len(self.starts) == 1:
            log("touch engine ready (%dx%d) - inside the emulator" % (self.w, self.h))

    def start(self):
        self.stop()
        self._size()
        if ANDROID_HOME:
            return self._start_android()
        a = self._adb()
        try:
            _sp.run(a + ["shell", "pkill -f hdtouch_ ; true"], timeout=10, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, creationflags=_NOWIN)
        except Exception:
            pass
        name = "hdtouch_%d" % (os.getpid() % 100000)
        s = _socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        _sp.run(a + ["forward", "tcp:%d" % port, "localabstract:" + name], timeout=10, creationflags=_NOWIN,
                stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)
        self.port = port
        self.proc = _sp.Popen(a + ["shell", "app_process -Djava.class.path=/data/local/tmp/maxpresent.jar "
                                   "/data/local/tmp com.netease.maxpresent.MaxPresent socket " + name],
                              stdout=_sp.PIPE, stderr=_sp.STDOUT, creationflags=_NOWIN)
        ready = _th.Event()

        def _rd(p=self.proc):
            for line in p.stdout:
                if b"Start local socket" in line:
                    ready.set()
        _th.Thread(target=_rd, daemon=True).start()
        ready.wait(8)
        time.sleep(0.3)
        c = _socket.create_connection(("127.0.0.1", port), timeout=5)
        c.settimeout(5)
        self.sock = c
        now = time.time()
        self.starts = [t for t in getattr(self, "starts", []) if now - t < 60] + [now]
        if len(self.starts) == 1:
            log("touch engine ready (%dx%d)" % (self.w, self.h))
        elif len(self.starts) == 6:
            log("PROBLEM: touch engine restarted 6 times in a minute - is another bot or tool using the emulator?")

    def send(self, txt):
        with self.lock:
            for attempt in range(2):
                try:
                    if self.sock is None or (self.proc and self.proc.poll() is not None):
                        self.start()
                    self.sock.sendall(txt.encode())
                    return True
                except Exception as e:
                    log("touch engine problem (%s) - restarting it" % e)
                    self.sock = None
                    time.sleep(0.5)
            return False

    def _n(self, x, y):
        return (min(max(x / self.w, 0.0), 0.9999), min(max(y / self.h, 0.0), 0.9999))

    def down(self, x, y, c=0):
        return self.send("d %d %.5f %.5f 50\nc\n" % ((c,) + self._n(x, y)))

    def move(self, x, y, c=0):
        return self.send("m %d %.5f %.5f 50\nc\n" % ((c,) + self._n(x, y)))

    def up(self, c=0):
        return self.send("u %d\nc\n" % c)

    def tap(self, x, y, hold=0.06):
        self.down(x, y); time.sleep(hold); self.up()

    def swipe(self, a, b, duration=0.35, steps=None):
        steps = steps or max(6, int(duration / 0.02))
        self.down(*a)
        time.sleep(0.05)
        for i in range(1, steps + 1):
            self.move(a[0] + (b[0] - a[0]) * i / float(steps), a[1] + (b[1] - a[1]) * i / float(steps))
            time.sleep(duration / steps)
        time.sleep(0.08)          # stop before lifting so the map does not fling
        self.up()

    def path(self, pts, speed=850.0, step_px=14.0, hold=0.18):
        self.down(*pts[0])
        time.sleep(hold)
        dt = step_px / speed
        if ANDROID_HOME:
            # From the PC every move also costs ~4 ms on the adb link, so the finger really travels
            # at about 3/4 of the set speed - and that is the speed the game was proven on. Inside
            # the emulator the link is instant: without this pause the same setting drags ~45%
            # faster (5.8 s instead of 8.9 s for the same field) and the game skips plots.
            dt += 0.0043
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            d = max(1.0, ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5)
            n = max(1, int(d / step_px))
            for i in range(1, n + 1):
                self.move(x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n)
                time.sleep(dt)
        time.sleep(0.05)
        self.up()

    def pinch_in(self, cx=None, cy=None, r0=None, r1=None, steps=12):
        """Two fingers move towards each other = zoom OUT in Hay Day."""
        cx = self.w * 0.5 if cx is None else cx
        cy = self.h * 0.5 if cy is None else cy
        r0 = r0 or self.w * 0.26
        r1 = r1 or self.w * 0.06
        self.down(cx - r0, cy, 0); self.down(cx + r0, cy, 1)
        time.sleep(0.05)
        for i in range(1, steps + 1):
            r = r0 + (r1 - r0) * i / float(steps)
            self.move(cx - r, cy, 0); self.move(cx + r, cy, 1)
            time.sleep(0.025)
        time.sleep(0.05)
        self.up(0); self.up(1)


TOUCH = Touch()


LOG_FILE = os.path.join(PARENT, "bot_log.txt")
SHOT_DIR = os.path.join(PARENT, "log_shots")


# The log the user reads keeps what was DONE (cut, sown, sold, baked, visitors) and every PROBLEM.
# Lines starting with these words are routine steps and go to debug/detail.log only.
QUIET_LOG = ("timer bar or menu still", "starting in", "zooming out", "centering shop", "shop seen but puppet", "field grid learned",
             "silo has", "advert not available", "screen still busy", "screen settled", "camera moved up to",
             "farm found after panning", "touch engine ready", "wheat count read as", "fast screenshot failed",
             "exact field outline loaded", "Hay Day is back", "opening Hay Day", "waiting - ", "probe: ",
             "wheat is ripe in", "field shows fuller", "advert: this")


def log(*a):
    try:
        HEART["t"] = time.time()
    except NameError:
        pass
    line = " ".join([time.strftime("%H:%M:%S"), "[HayDay v%s]" % VERSION] + [str(x) for x in a])
    msg = line.split("] ", 1)[-1]
    if msg.startswith(QUIET_LOG):
        # routine chatter: kept out of the log the user reads, written to debug/detail.log for fault finding
        try:
            p = os.path.join(DBG_DIR, "detail.log")
            os.makedirs(DBG_DIR, exist_ok=True)
            if os.path.exists(p) and os.path.getsize(p) > 1500000:
                os.replace(p, p + ".old")
            with open(p, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass
        return
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def dbg(scr, tag):
    if not DEBUG_SHOTS:
        return
    try:
        os.makedirs(SHOT_DIR, exist_ok=True)
        cv2.imwrite(os.path.join(SHOT_DIR, time.strftime("%H%M%S_") + tag + ".jpg"), scr.img,
                    [cv2.IMWRITE_JPEG_QUALITY, 80])
        files = sorted(os.listdir(SHOT_DIR), key=lambda f: os.path.getmtime(os.path.join(SHOT_DIR, f)))
        for f in files[:-60]:                    # oldest first (by time, not by name: names restart at midnight)
            os.remove(os.path.join(SHOT_DIR, f))
    except Exception:
        pass


# ----------------------------------------------------------------- self-check / debug system
# Every step is written to debug/events.log, every problem to debug/problems.txt together with a
# screenshot of the moment, and debug/status.txt always shows what the bot is doing right now.
# A watchdog thread restarts the bot when the main loop stops moving.
DBG_DIR = os.path.join(PARENT, "debug")
STATS = {"since": time.strftime("%Y-%m-%d %H:%M:%S"), "harvests": 0, "sowings": 0, "crates_listed": 0,
         "coin_collections": 0, "adverts": 0, "hayday_restarts": 0, "problems": 0, "retries_ok": 0,
         "last_step": "start", "last_step_at": time.strftime("%H:%M:%S"), "last_problem": "-"}
HEART = {"t": time.time()}


def _dbg_write(name, text, limit=1500000):
    try:
        os.makedirs(DBG_DIR, exist_ok=True)
        fp = os.path.join(DBG_DIR, name)
        if os.path.exists(fp) and os.path.getsize(fp) > limit:
            os.replace(fp, fp + ".old")
        with open(fp, "a", encoding="utf-8") as f:
            f.write(text + "\n")
    except Exception:
        pass


def _status():
    try:
        os.makedirs(DBG_DIR, exist_ok=True)
        with open(os.path.join(DBG_DIR, "status.txt"), "w", encoding="utf-8") as f:
            f.write("HayDay bot v%s   status at %s\n\n" % (VERSION, time.strftime("%H:%M:%S")))
            for k, v in STATS.items():
                f.write("%-18s %s\n" % (k, v))
            f.write("%-18s %s\n" % ("wheat (tracked)", state.get("wheat") if "state" in globals() else "?"))
    except Exception:
        pass


def step(name, **info):
    """Record one finished step (harvest, sow, listing ...)."""
    HEART["t"] = time.time()
    STATS["last_step"] = name
    STATS["last_step_at"] = time.strftime("%H:%M:%S")
    key = {"harvest": "harvests", "sow": "sowings", "listed": "crates_listed", "coins": "coin_collections",
           "advert": "adverts", "restart": "hayday_restarts", "retry_ok": "retries_ok"}.get(name)
    if key:
        STATS[key] += 1
    _dbg_write("events.log", "%s %s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), name,
                                           " ".join("%s=%s" % kv for kv in info.items())))
    _status()


def problem(name, detail="", scr=None):
    """Something did not go as expected: write it down with a screenshot so it can be looked at later."""
    STATS["problems"] += 1
    STATS["last_problem"] = "%s %s %s" % (time.strftime("%H:%M:%S"), name, detail)
    shotname = ""
    try:
        os.makedirs(DBG_DIR, exist_ok=True)
        if scr is None:
            scr = shot()
        shotname = time.strftime("%H%M%S_") + "".join(c if c.isalnum() or c in "-_" else "_" for c in name) + ".jpg"
        cv2.imwrite(os.path.join(DBG_DIR, shotname), scr.img, [cv2.IMWRITE_JPEG_QUALITY, 80])
        pics = sorted((f for f in os.listdir(DBG_DIR) if f.endswith(".jpg")),
                      key=lambda f: os.path.getmtime(os.path.join(DBG_DIR, f)))
        for f in pics[:-150]:
            os.remove(os.path.join(DBG_DIR, f))
    except Exception:
        pass
    _dbg_write("problems.txt", "%s  %-28s %s  [%s]" % (time.strftime("%Y-%m-%d %H:%M:%S"), name, detail, shotname))
    log("PROBLEM:", name, detail)
    _status()


def _watchdog():
    while True:
        time.sleep(10)
        idle = time.time() - HEART["t"]
        if idle > 200:
            try:
                _dbg_write("problems.txt", "%s  %-28s no step for %ds - bot is restarted by the guard" % (
                    time.strftime("%Y-%m-%d %H:%M:%S"), "main loop frozen", idle))
                with open(os.path.join(DBG_DIR, "freeze_trace.txt"), "a") as f:
                    f.write("\n==== %s frozen for %ds\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), idle))
                    faulthandler.dump_traceback(file=f, all_threads=True)
                log("PROBLEM: main loop frozen for %ds - restarting the bot" % idle)
            except Exception:
                pass
            os._exit(3)


_th.Thread(target=_watchdog, daemon=True).start()


# ----------------------------------------------------------------- vision
_tpl_cache = {}


def tpl(name, scale):
    key = (name, round(scale, 3))
    if key not in _tpl_cache:
        im = cv2.imread(os.path.join(TPL_DIR, name + ".png"))
        if scale != 1.0:
            im = cv2.resize(im, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        _tpl_cache[key] = im
    return _tpl_cache[key]


_cap = {"adb": False}


def _adb_screencap():
    raw = dev.adb.raw_shell("screencap -p", ensure_unicode=False)
    return cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)


def grab():
    """Screenshot with a time limit; if the fast method hangs, use plain adb screencap
    for a minute and then try the fast one again."""
    if _cap["adb"] and time.time() - _cap.get("since", 0) > 60:
        _cap["adb"] = False
    if not _cap["adb"]:
        import concurrent.futures as cf
        ex = cf.ThreadPoolExecutor(1)
        fut = ex.submit(dev.snapshot)
        try:
            img = fut.result(timeout=8)
            ex.shutdown(wait=False)
            if img is not None and img.shape[1] > img.shape[0]:
                return img
        except Exception:
            ex.shutdown(wait=False)
        log("fast screenshot failed - using adb screencap for a minute")
        _cap["adb"] = True
        _cap["since"] = time.time()
    for _ in range(3):
        img = _adb_screencap()
        if img is not None:
            if img.shape[0] > img.shape[1]:          # portrait buffer -> rotate to landscape
                img = cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
            return img
        sleep(1)
    raise RuntimeError("no screenshot from the emulator")


class Screen:
    """One screenshot plus helpers. Coordinates are device pixels."""

    def __init__(self, img=None):
        self.img = img if img is not None else grab()
        self.h, self.w = self.img.shape[:2]
        self.s = self.w / 960.0          # templates were cut at 960x540
        self.mf = 0.5 if self.w >= 900 else 1.0          # match on half size only for big screens
        self.small = cv2.resize(self.img, None, fx=self.mf, fy=self.mf, interpolation=cv2.INTER_AREA) if self.mf != 1.0 else self.img
        self._memo = {}

    def P(self, fx, fy):                 # fraction -> pixel
        return int(fx * self.w), int(fy * self.h)

    def find_all(self, name, thr=0.80, region=None, scales=(1.0, 0.85, 1.15, 0.72)):
        """Return [(cx, cy, score, (x1,y1,x2,y2))] best first, non-overlapping.
        Matching runs on a half-size image for speed."""
        if self.w < 900:
            thr = thr - 0.12          # small screens: blurrier images, lower scores
        key = (name, thr, tuple(region) if region else None)
        if key in self._memo:
            return self._memo[key]
        img = self.small
        ox = oy = 0
        if region:
            x1, y1, x2, y2 = [max(0, int(int(v) * self.mf)) for v in region]
            img = img[y1:y2, x1:x2]
            ox, oy = x1, y1
        hits = []
        for sc in scales:
            t = tpl(name, self.s * sc * self.mf)
            th, tw = t.shape[:2]
            if th < 6 or tw < 6 or th >= img.shape[0] or tw >= img.shape[1]:
                continue
            res = cv2.matchTemplate(img, t, cv2.TM_CCOEFF_NORMED)
            ys, xs = np.where(res >= thr)
            for y, x in zip(ys, xs):
                k = 1.0 / self.mf
                hits.append((float(res[y, x]), int((x + ox) * k), int((y + oy) * k), int(tw * k), int(th * k)))
            if hits and max(h[0] for h in hits) > 0.93:
                break                         # good enough, skip other scales
        hits.sort(reverse=True)
        out = []
        for sc, x, y, tw, th in hits:
            cx, cy = x + tw // 2, y + th // 2
            if all(abs(cx - o[0]) > tw * 0.6 or abs(cy - o[1]) > th * 0.6 for o in out):
                out.append((cx, cy, sc, (x, y, x + tw, y + th)))
        self._memo[key] = out
        return out

    def find(self, name, thr=0.80, region=None, **kw):
        r = self.find_all(name, thr, region, **kw)
        return r[0] if r else None

    # --- colour masks (HSV-free, measured RGB rules from the FarmBot work)
    def _rgb(self):
        b, g, r = [self.img[:, :, i].astype(np.int16) for i in range(3)]
        return r, g, b

    def play_area(self):
        """Where fields can be: not the HUD, not the shop, not any button."""
        if "play" in self._memo:
            return self._memo["play"]
        m = np.zeros((self.h, self.w), np.uint8)
        x1, y1, x2, y2 = self.P(0.08, 0.12) + self.P(0.90, 0.86)
        m[y1:y2, x1:x2] = 1
        boxes = [h[3] for h in self.find_all("shop_stall", 0.70)]
        boxes += [b[:4] for b in self.danger_boxes()]
        for n in ("sickle", "sickle2"):
            boxes += [h[3] for h in self.find_all(n, 0.75)]
        for bx in boxes:
            a, b, c, d = [int(v) for v in bx]
            m[max(0, b - 10):d + 10, max(0, a - 10):c + 10] = 0
        self._memo["play"] = m
        return m

    def _raw_ripe(self):
        r, g, b = self._rgb()
        m = ((r > 225) & (g > 190) & (g < 240) & (b < 80) & (r - g > 10)).astype(np.uint8)
        return m * self.play_area()

    def _raw_soil(self):
        r, g, b = self._rgb()
        m = ((r >= 135) & (r <= 175) & (g >= 60) & (g <= 92) & (b >= 18) & (b <= 52)).astype(np.uint8)
        # field soil has furrows (striped texture); dirt paths are smooth
        gray = cv2.cvtColor(self.img, cv2.COLOR_BGR2GRAY).astype(np.float32)
        k = max(5, int(9 * self.s)) | 1
        mu = cv2.blur(gray, (k, k))
        sd = np.sqrt(np.maximum(cv2.blur(gray * gray, (k, k)) - mu * mu, 0))
        m[sd < 10] = 0
        return m * self.play_area()

    def _raw_grow(self):
        r, g, b = self._rgb()
        m = ((np.abs(r - g) < 15) & (g > 90) & (g < 200) & (b < 80))          # young sprouts
        m |= (r > 118) & (g > r) & (g - r < 45) & (b < 60)                      # tall green wheat
        return m.astype(np.uint8) * self.play_area()

    def farm(self):
        """The wheat-field area: biggest patch of soil + crops. Stray dirt or
        yellow things elsewhere on the farm are ignored."""
        if "farm" in self._memo:
            return self._memo["farm"]
        k = max(5, int(17 * self.s))
        core = cv2.morphologyEx(self._raw_soil() | self._raw_ripe() | self._raw_grow(), cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
        n, lab, st, _ = cv2.connectedComponentsWithStats(core, 8)
        m = np.zeros_like(core)
        if n > 1:
            i = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
            big = st[i, cv2.CC_STAT_AREA]
            for j in range(1, n):                 # keep the biggest patch and any other real field patch
                if st[j, cv2.CC_STAT_AREA] >= max(big * 0.2, 800 * self.s * self.s):
                    m[lab == j] = 1
            m = cv2.dilate(m, np.ones((k, k), np.uint8))
        self._memo["farm"] = m
        return m

    def ripe_mask(self):
        return self._raw_ripe() * self.farm()

    def soil_mask(self):
        return self._raw_soil() * self.farm()

    def blobs(self, mask, min_area):
        k = np.ones((5, 5), np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k)
        n, lab, stats, cent = cv2.connectedComponentsWithStats(mask, 8)
        out = []
        for i in range(1, n):
            if stats[i, cv2.CC_STAT_AREA] >= min_area * self.s * self.s:
                out.append((stats[i], cent[i], lab == i))
        return out

    def danger_boxes(self):
        """Boxes we must never tap: diamond buttons, speed-ups, '+' (buy) buttons."""
        boxes = []
        for n, thr in (("diamond_btn", 0.78), ("speedup", 0.80), ("plus", 0.82), ("clear_sale", 0.78),
                       ("ad_pill", 0.74), ("ad_pill2", 0.74), ("bk_plus", 0.78), ("bk_speed", 0.76)):
            for h in self.find_all(n, thr):
                x1, y1, x2, y2 = h[3]
                pad = int(8 * self.s)
                boxes.append((x1 - pad, y1 - pad, x2 + pad, y2 + pad, n))
        return boxes


def shot():
    return Screen()


_fg = {"t": 0, "ok": False}


def hayday_in_front():
    """True only when Hay Day is the app on screen (checked at most every 2 s)."""
    if time.time() - _fg["t"] > 2:
        try:
            out = dev.shell("dumpsys window windows | grep -E 'mCurrentFocus|mFocusedApp'") or ""
            if HAYDAY_PKG in out:
                _fg["ok"] = True
            else:
                out2 = dev.shell("dumpsys activity activities | grep -E 'mResumedActivity|ResumedActivity'") or ""
                _fg["ok"] = HAYDAY_PKG in out2
                if not _fg["ok"] and time.time() - _fg.get("logged", 0) > 30:
                    _fg["logged"] = time.time()
                    log("front app check:", (out.strip() + " | " + out2.strip())[:200])
        except Exception:
            _fg["ok"] = False
        _fg["t"] = time.time()
    return _fg["ok"]


def safe_touch(x, y, scr=None, why=""):
    if not hayday_in_front():
        log("Hay Day is not in front - tap refused (%s)" % why)
        return False
    scr = scr or shot()
    for x1, y1, x2, y2, n in scr.danger_boxes():
        if x1 <= x <= x2 and y1 <= y <= y2:
            log("BLOCKED tap at", (x, y), "- on", n, why)
            return False
    TOUCH.tap(int(x), int(y))
    return True


DRAG_SPEED = 1150      # pixels per second while dragging the sickle / seed (finger stays down)


def drag_path(points, dur_per_pt=None):
    """Press, hold a moment so the game picks up the tool, then move the finger
    through every point at DRAG_SPEED and release. One continuous drag."""
    if not hayday_in_front():
        log("Hay Day is not in front - drag refused")
        return
    pts = [(float(x), float(y)) for x, y in points]
    if len(pts) < 2:
        return
    try:
        draw_path(shot(), pts, "last_drag.jpg")
    except Exception:
        pass
    TOUCH.path(pts, speed=DRAG_SPEED)


def compress(path, tol=2.0):
    """Keep only the corners of a path (straight runs need no middle points)."""
    if len(path) < 3:
        return path
    out = [path[0]]
    for a, b, c in zip(path, path[1:], path[2:]):
        cross = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
        if abs(cross) > tol * 14:
            out.append(b)
    out.append(path[-1])
    return out


def zigzag(mask_list, scr, step=14):
    """Grid points over the given masks, bottom row first, alternating L/R."""
    m = np.zeros((scr.h, scr.w), bool)
    for mm in mask_list:
        m |= mm
    st = max(8, int(step * scr.s))
    rows = []
    for y in range(scr.h - 1, 0, -st):
        xs = [x for x in range(0, scr.w, st) if m[y, x]]
        if xs:
            rows.append((y, xs))
    pts = []
    for i, (y, xs) in enumerate(rows):
        pts += [(x, y) for x in (xs if i % 2 == 0 else xs[::-1])]
    return pts[:260]


# ----------------------------------------------------------------- reading numbers
_digits = None


def _digit_tpls():
    global _digits
    if _digits is None:
        _digits = {}
        for d in range(10):
            m = cv2.imread(os.path.join(TPL_DIR, "digits", "d%d.png" % d), 0)
            if m is not None:
                _digits[d] = (cv2.resize(m, (12, 20)) > 127).astype(np.float32), m.shape[1] / float(m.shape[0])
    return _digits


def read_number(img, dark=False):
    """Read the game's white, black-outlined digits in an image crop. dark=True: the same digits
    on a cream label (the seed menu's count), where the label itself is nearly white. None if unsure."""
    b, g, r = [img[:, :, i].astype(np.int16) for i in range(3)]
    if dark:                                   # label is cream: only the pure white inside of the digits counts
        wh = ((r > 232) & (g > 232) & (b > 236)).astype(np.uint8)
    else:
        wh = ((r > 215) & (g > 215) & (b > 205)).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(wh, 4)
    hs, ws = img.shape[:2]
    parts = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if x == 0 or y == 0 or x + w >= ws or y + h >= hs:
            continue                                     # cut by the crop edge - not a digit
        if hs * 0.25 < h < hs * 0.85 and w < h * 1.1 and a > 15:
            parts.append((x, (lab[y:y + h, x:x + w] == i).astype(np.uint8)))
    if not parts:
        return None
    parts.sort(key=lambda t: t[0])
    tp = _digit_tpls()
    out = ""
    for x, m in parts:
        v = cv2.resize(m * 255, (12, 20)) > 127
        v = v.astype(np.float32)
        asp = m.shape[1] / float(m.shape[0])
        best, bs = None, -1
        for d, (t, ta) in tp.items():
            sc = 1 - np.abs(v - t).mean() - 0.5 * abs(asp - ta)
            if sc > bs:
                best, bs = d, sc
        if bs < 0.6:
            if dark and not out:
                continue             # a white bit of the product picture left of the number - not a digit
            return None
        out += str(best)
    return int(out) if out and len(out) <= 3 else None


def wheat_tile(s):
    """The wheat picture in the silo list of the New Sale window (only looked for on the silo list)."""
    if sale_view(s) != "silo":
        return None
    # The picture match alone is not enough: with a 3-digit count lying over the wheat, CORN
    # scored higher than wheat and its count (2) was taken for the wheat. Wheat is the only crop
    # that is golden all over, so every candidate must also pass that colour test.
    best = None
    for h in s.find_all("silo_wheat", 0.50, region=(185 * s.s, 95 * s.s, 535 * s.s, 520 * s.s)):
        g = gold_share(s, h)
        if g >= GOLD_MIN and (best is None or h[2] + g > best[0]):
            best = (h[2] + g, h)
    return best[1] if best else None


def gold_share(s, h):
    """How much of the icon at `h` is wheat-gold, counted among its COLOURED pixels only
    (wheat ~0.75, corn ~0.3-0.63, carrot ~0.58). The white digits of the count lying over the icon
    and the cream paper behind it are left out: with a three-digit count ("188") covering half the
    wheat, the share of the whole patch fell under the limit and the wheat was 'not seen'."""
    k = s.s
    cx, cy = int(h[0]), int(h[1])
    p = s.img[max(0, cy - int(26 * k)):cy + int(22 * k), max(0, cx - int(26 * k)):cx + int(18 * k)].astype(np.int16)
    if p.size == 0:
        return 0.0
    b, g, r = p[..., 0], p[..., 1], p[..., 2]
    col = (p.max(axis=2) - p.min(axis=2)) > 60
    n = int(col.sum())
    if n < 150 * k * k:
        return 0.0
    return float((col & (r > 190) & (g > 150) & (b < 120) & (r >= g)).sum()) / n


GOLD_MIN = 0.68        # wheat icon: at least this share of gold (see gold_share)


def sale_wheat_count(s):
    """Wheat count on the wheat tile of the New Sale screen. Read only next to the wheat picture
    itself - never from a fixed place, where another item's number could be standing."""
    t = wheat_tile(s)
    if not t:
        return None
    cx, cy = t[0], t[1]
    x1, y1, x2, y2 = [int(v) for v in (cx - 23 * s.s, cy - 10 * s.s, cx + 79 * s.s, cy + 53 * s.s)]
    n = read_number(s.img[max(0, y1):y2, max(0, x1):x2])
    return n if n is not None and n <= 999 else None


# ----------------------------------------------------------------- state
def load_state():
    try:
        st = json.load(open(STATE_FILE))
        st["wheat"] = min(150, st.get("wheat", 0))
        return st
    except Exception:
        return {"wheat": START_WHEAT, "silo_full": False}


state = load_state()


def save_state():
    json.dump(state, open(STATE_FILE, "w"))


# ----------------------------------------------------------------- popups
VIS = {"next": 0.0, "hold": [], "bad": []}      # visitor round timing, waiting visitors, wrong spots


_OCR = {"eng": None, "tried": False}


def read_text(img):
    """Read the words in a small picture with the OCR library (rapidocr, installed by install_ocr.bat).
    Returns (TEXT in capitals, confidence) or (None, 0) when the library is not there or sees nothing."""
    if not _OCR["tried"]:
        _OCR["tried"] = True
        try:
            from rapidocr_onnxruntime import RapidOCR
            _OCR["eng"] = RapidOCR()
            log("text reading is on (OCR library found)")
        except Exception as e:
            log("text reading is off - OCR library not installed (%s)" % str(e)[:60])
    if _OCR["eng"] is None:
        return None, 0.0
    best = (None, 0.0)
    for up in (1, 2):
        try:
            a = img if up == 1 else cv2.resize(img, None, fx=up, fy=up, interpolation=cv2.INTER_CUBIC)
            a = cv2.copyMakeBorder(a, 6, 6, 6, 6, cv2.BORDER_REPLICATE)
            res, _t = _OCR["eng"](a)
        except Exception:
            res = None
        if not res:
            continue
        txt = " ".join(r[1] for r in res).upper()
        txt = "".join(ch for ch in txt if ch.isalpha() or ch == " ").strip()
        conf = min(float(r[2]) for r in res)
        if txt and conf > best[1]:
            best = (txt, conf)
    return best


def name_is(txt, word):
    """True when the read text is this word, a wrong letter allowed ("BREAO" is bread, "CORN BREAD" is not)."""
    import difflib
    t = txt.replace(" ", "")
    return abs(len(t) - len(word)) <= 1 and difflib.SequenceMatcher(None, t, word).ratio() >= 0.8


NAMES_DIR = os.path.join(RES, "names")       # product names as the game writes them: wheat.png, bread.png,
                                             # other_*.png (known, neither) and new_*.png (seen, not yet sorted)


def visitor_name(scr, v):
    """Tap the product picture of the open visitor dialog: the game then shows a small bubble with the
    product's NAME. Returns (label, name picture): label 'wheat' / 'bread' / 'other' when the name is one
    the bot knows, None when it is new (then it is stored as new_N.png) or when no bubble came up."""
    k = scr.s
    cx, cy = v[0], v[1]
    TOUCH.tap(int(cx + 108 * k), int(cy - 247 * k))
    sleep(0.55)
    s = shot()
    if not s.find("visitor_wait", 0.80):
        return None, None
    x1, x2 = int(cx + 25 * k), int(cx + 197 * k)
    y1, y2 = int(max(0, cy - 396 * k)), int(max(0, cy - 364 * k))
    strip = s.img[y1:y2, max(0, x1):x2]
    if strip.size == 0 or strip.shape[0] < 20 * k:
        return None, None
    c = strip.astype(np.int16)
    paper = (c[:, :, 2] > 225) & (c[:, :, 1] > 215) & (c[:, :, 0] > 180) & (c[:, :, 0] < 232)   # the bubble
    ink = c.min(2) > 240                                                                      # white letters
    if paper.mean() < 0.35 or ink.mean() < 0.03:
        return None, None
    cols = np.where(ink.sum(0) >= 2)[0]
    rows = np.where(ink.sum(1) >= 2)[0]
    name = strip[max(0, rows[0] - 4):rows[-1] + 5, max(0, cols[0] - 4):cols[-1] + 5]
    if name.shape[1] < 20 * k:
        return None, None
    txt, conf = read_text(name)
    if txt and len(txt.replace(" ", "")) >= 3 and conf >= 0.45:
        VIS["name"] = txt.title()
        if name_is(txt, "WHEAT"):
            return "wheat", name
        if name_is(txt, "BREAD"):
            return "bread", name
        return "other", name
    best = (0.0, None)
    try:
        files = sorted(os.listdir(NAMES_DIR))
    except Exception:
        files = []
    for f in files:
        if not f.endswith(".png"):
            continue
        t = cv2.imread(os.path.join(NAMES_DIR, f))
        if t is None:
            continue
        if abs(k - 1.0) > 0.02:
            t = cv2.resize(t, None, fx=k, fy=k)
        if abs(t.shape[1] - name.shape[1]) > 8 * k or t.shape[0] > strip.shape[0] or t.shape[1] > strip.shape[1]:
            continue                               # another length: another word
        sc = float(cv2.matchTemplate(strip, t, cv2.TM_CCOEFF_NORMED).max())
        if sc > best[0]:
            best = (sc, f)
    if best[0] >= 0.88:
        lab = best[1].split(".")[0].split("_")[0]
        return (lab if lab in ("wheat", "bread", "other") else None), name
    try:                                           # a name not seen before: keep it, to be sorted later
        os.makedirs(NAMES_DIR, exist_ok=True)
        n = len([f for f in files if f.startswith("new_")]) + 1
        if n <= 60:
            cv2.imwrite(os.path.join(NAMES_DIR, "new_%02d.png" % n), name)
    except Exception:
        pass
    return None, name


def visitor_dialog(scr, v):
    """Answer an open visitor dialog by the owner's rule:
       wheat or bread and we have enough -> 'Yes, here you go'
       wheat or bread but not enough     -> 'Wait a moment' (the visitor stays and waits)
       anything else                     -> 'No, sorry' (the visitor leaves)
    Returns 'gave', 'hold' or 'sent'."""
    k = scr.s
    cx, cy = v[0], v[1]
    reg = (cx + 15 * k, cy - 330 * k, cx + 255 * k, cy - 190 * k)
    w = scr.find("v_wheat", 0.84, region=reg)
    b = scr.find("v_bread", 0.84, region=reg)
    if b:
        # pancakes look like a loaf to the matcher; their orange-red share tells them apart
        # (bread about 5 %, pancakes with syrup about 25 %)
        x1, y1, x2, y2 = [int(t) for t in b[3]]
        c = scr.img[max(0, y1):y2, max(0, x1):x2].astype(np.int16)
        if c.size and float(((c[:, :, 2] > 200) & (c[:, :, 2] - c[:, :, 1] > 80) & (c[:, :, 0] < 90)).mean()) > 0.12:
            b = None
    item, hit = None, None
    if w and (not b or w[2] >= b[2]):
        item, hit = "wheat", w
    elif b:
        item, hit = "bread", b
    if hit and abs(hit[0] - (cx + 117 * k)) > 40 * k:
        item = None                      # not alone in the middle: the order has more than one product
    dbg(scr, "v_dialog")
    # the written name beats the picture: look-alikes (pancakes / bread) have different names
    VIS["name"] = ""
    label, name_img = visitor_name(scr, v)
    if label in ("wheat", "bread"):
        item = label
    elif label == "other":
        item = None
    elif name_img is not None and item == "wheat" and w and w[2] >= 0.93:
        try:                             # the wheat picture is unmistakable: learn how its name is written
            if not os.path.exists(os.path.join(NAMES_DIR, "wheat.png")):
                cv2.imwrite(os.path.join(NAMES_DIR, "wheat.png"), name_img)
        except Exception:
            pass
    # "have / need" under the product: our own count is white when it is enough, red when it is not.
    # Read both numbers (white digits only): a red or unreadable count means "not enough".
    yy1, yy2 = int(cy - 244 * k), int(cy - 200 * k)
    have = read_number(scr.img[max(0, yy1):yy2, int(cx + 100 * k):int(cx + 158 * k)], dark=True)
    need = read_number(scr.img[max(0, yy1):yy2, int(cx + 168 * k):int(cx + 225 * k)], dark=True)
    enough = have is not None and need is not None and have >= need

    def answer_no(why):
        log(why + " - 'No, sorry'")
        dbg(scr, "v_sent")
        if safe_touch(cx + 237 * k, cy, scr, "visitor no"):
            sleep(1.2)
            step("visitor_sent")
        return "sent"

    def answer_yes(what):
        log("visitor wants %s %s and we have %s - 'Yes, here you go'" % (need, what, have))
        if safe_touch(cx + 120 * k, cy + 68 * k, scr, "visitor yes"):
            sleep(1.5)
            progress()
            if what == "wheat":
                VIS["wheat_wait"] = 0
            step("visitor_gave", item=what)
            return "gave"
        return "hold"

    def answer_wait(what):
        TOUCH.tap(int(cx), int(cy))
        sleep(1.0)
        if what == "wheat":
            VIS["wheat_wait"] = time.time() + 900
            VIS["wheat_need"] = need or 20
        step("visitor_hold", item=what)
        return "hold"

    if item is None:
        # any other product: served at once when the stock is there, otherwise sent away
        if enough:
            return answer_yes(VIS.get("name") or "of another product")
        return answer_no("visitor wants %s and it is not in stock" % (VIS.get("name") or "something else than wheat/bread"))
    cap = state.get("silo_cap" if item == "wheat" else "barn_cap")
    keep = KEEP_IN_SILO if item == "wheat" else 0
    if need is not None and cap and need + keep > cap:
        # more than the store can ever hold: waiting would never end
        return answer_no("visitor wants %d %s, the %s only holds %d" % (need, item, "silo" if item == "wheat" else "barn", cap))
    if enough and have - need >= keep:
        return answer_yes(item)
    if item == "wheat" and enough:
        log("visitor wants %s wheat, silo has %s - giving would leave less than %d: 'Wait a moment'"
            % (need, have, KEEP_IN_SILO))
    else:
        log("visitor wants %s %s but there is not enough yet - 'Wait a moment'" % (need if need is not None else "some", item))
    return answer_wait(item)


def visitor_bubbles(scr):
    """Speech bubbles of waiting visitors: small cream blobs with a coloured picture inside."""
    im, k = scr.img, scr.s
    b, g, r = [im[:, :, i].astype(int) for i in range(3)]
    m = ((r >= 230) & (g >= 212) & (g <= 242) & (b >= 180) & (b <= 232) & (r - b >= 12) & (r - b <= 62))
    m = cv2.morphologyEx(m.astype(np.uint8) * 255, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    hsv = cv2.cvtColor(im, cv2.COLOR_BGR2HSV)
    n, lab, st, cen = cv2.connectedComponentsWithStats(m)
    out = []
    for i in range(1, n):
        x, y, w, h, a = [int(t) for t in st[i]]
        if not (16 * k <= w <= 42 * k and 14 * k <= h <= 38 * k and a >= 0.40 * w * h and a >= 200 * k * k):
            continue
        cx, cy = float(cen[i][0]), float(cen[i][1])
        if cx < 95 * k or cx > scr.w - 115 * k or cy < 55 * k or cy > scr.h - 70 * k:
            continue                     # game buttons along the edges
        sub = hsv[y + h // 6:y + h - h // 4, x + w // 6:x + w - w // 6]
        if int(((sub[:, :, 1] > 110) & (sub[:, :, 2] > 90)).sum()) < 60 * k * k:
            continue                     # no picture inside: a roof, a dome, snow...
        out.append((cx, cy))
    return out


VIS_ZONE = (15, -70, 190, 90)        # where visitors stand, measured from the middle of the order board


def visitor_people(scr):
    """Visitors standing between the order board and the house, found by comparing that patch of
    the farm with a picture of the same patch when nobody stands there. Works without a speech bubble."""
    if scr.w != 960 or not os.path.exists(os.path.join(TPL_DIR, "visitor_bg.png")) \
            or not os.path.exists(os.path.join(TPL_DIR, "order_board.png")):
        return []
    bd = scr.find("order_board", 0.70)
    if not bd:
        return []
    x, y = int(bd[0]), int(bd[1])
    x1, y1, x2, y2 = x + VIS_ZONE[0], y + VIS_ZONE[1], x + VIS_ZONE[2], y + VIS_ZONE[3]
    if x1 < 0 or y1 < 0 or x2 > scr.w or y2 > scr.h:
        return []
    bg8 = tpl("visitor_bg", 1.0)
    if (y2 - y1, x2 - x1) != bg8.shape[:2]:
        return []
    # the board only gives the rough place: line the patch up exactly on the house (it never moves)
    hs = bg8[0:70, 85:175]
    ya, xa = max(0, y1 - 8), max(0, x1 + 85 - 8)
    win = scr.img[ya:y1 + 70 + 8, xa:x1 + 175 + 8]
    if win.shape[0] > hs.shape[0] and win.shape[1] > hs.shape[1]:
        r = cv2.matchTemplate(win, hs, cv2.TM_CCOEFF_NORMED)
        _, mx, _, loc = cv2.minMaxLoc(r)
        if mx < 0.55:
            return []                    # not this house (other farm / other decoration): leave visitors alone
        x1, y1 = xa + loc[0] - 85, ya + loc[1]
        x2, y2 = x1 + bg8.shape[1], y1 + bg8.shape[0]
        if x1 < 0 or y1 < 0 or x2 > scr.w or y2 > scr.h:
            return []
    VIS["org"] = (x1, y1)                # the patch is lined up on the house: spots in it stay the same
    bg = bg8.astype(int)
    pt = scr.img[y1:y2, x1:x2].astype(int)
    m = (np.abs(pt - bg).max(axis=2) > 55).astype(np.uint8)
    # Not the house and its bushes (upper right): nothing there is ever tapped.
    hh, ww = m.shape
    yy, xx = np.mgrid[0:hh, 0:ww]
    ground = (yy > 46 + (xx - 45) * 55.0 / 130.0) & (yy < hh - 4) & (xx > 24) & (xx < ww - 3) \
        & ~((xx < 62) & (yy > 108))      # left strip = the board, lower left = the truck
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)) & ground.astype(np.uint8)
    if m.sum() > 0.45 * ground.sum():    # nearly everything differs: wrong place, do nothing
        return []
    md = cv2.dilate(m, np.ones((5, 5), np.uint8))
    n, lab, st, cen = cv2.connectedComponentsWithStats(md)
    out = []
    for i in range(1, n):
        bx, by, w, h, a = [int(t) for t in st[i]]
        if 20 <= w <= 46 and 18 <= h <= 42 and a >= 380:
            # the size of a speech bubble: its visitor stands right under it. (Clothes can have the
            # colour of the path, then the figure itself hardly shows - the bubble always does.)
            sub = pt[by:by + h, bx:bx + w]
            cream = ((sub[:, :, 2] >= 225) & (sub[:, :, 1] >= 205) & (sub[:, :, 0] >= 170) & (sub[:, :, 2] - sub[:, :, 0] >= 10))
            if cream.mean() > 0.30:
                tx, ty = bx + w // 2 + 4, by + h + 22
                if 0 <= tx < ww and 0 <= ty < hh and ground[ty, tx]:
                    out.append((ty + 14, float(x1 + tx), float(y1 + ty)))
                continue
        if h < 26 or w < 12 or a < 380 or h > 130:
            continue                     # too small for a person (snow flake, haze)
        # the figure standing in front is the lowest part of the blob (several visitors and their
        # speech bubbles can touch): tap its legs / lower body, on the changed pixels themselves
        comp = (lab == i) & (m > 0)
        ys, xs = np.nonzero(comp)
        if ys.size < 150:
            continue
        bot = int(ys.max())
        band = (ys >= bot - 22) & (ys <= bot - 8)
        if int(band.sum()) < 25:
            continue
        tx, ty = int(np.median(xs[band])), bot - 14
        if m[max(0, ty - 4):ty + 5, max(0, tx - 4):tx + 5].mean() < 0.45:
            continue
        if np.abs(pt[ty - 1:ty + 2, tx - 1:tx + 2] - bg[ty - 1:ty + 2, tx - 1:tx + 2]).max(axis=2).max() < 75:
            continue                     # the exact tap point must clearly be "not the background"
        out.append((bot, float(x1 + tx), float(y1 + ty)))
    out.sort(reverse=True)               # front-most first
    # never a spot under the game's own counters (coins, diamonds, event points, gift buttons in the
    # top right corner): when the house lies under them, their digits look like "something standing
    # there", and a tap on them opens a game window instead of a visitor
    kx, ky = scr.w / 960.0, scr.h / 540.0
    hud = [(760, 0, 960, 54), (825, 46, 960, 90), (800, 96, 960, 148)]
    def on_hud(px, py):
        return any(x1 * kx - 6 <= px <= x2 * kx and y1 * ky - 6 <= py <= y2 * ky + 6 for x1, y1, x2, y2 in hud)
    return [(px, py) for a, px, py in out if not on_hud(px, py)][:4]


def vis_fixed(p):
    """A place in the visitors' patch (measured from the house) where a tap has opened another
    window before - the house, the truck, a decoration. Returns its record or None."""
    o = VIS.get("org")
    if not o:
        return None
    rx, ry = p[0] - o[0], p[1] - o[1]
    for rec in state.get("vis_bad", []):
        if abs(rec[0] - rx) <= 12 and abs(rec[1] - ry) <= 12:
            return rec
    return None


def vis_wrong(p):
    """Remember a tap that opened another window. From the second time on the place is left alone."""
    o = VIS.get("org")
    if not o:
        return
    rec = vis_fixed(p)
    if rec:
        rec[2] += 1
    else:
        state.setdefault("vis_bad", []).append([int(p[0] - o[0]), int(p[1] - o[1]), 1])
        state["vis_bad"] = state["vis_bad"][-40:]
    save_state()


def visitor_round(scr):
    """Go to the waiting visitors (speech bubble above the head), open each order and answer it."""
    now = time.time()
    if not VISITOR_DEALS or now < VIS["next"]:
        return False
    VIS["hold"] = [h for h in VIS["hold"] if h[2] > now]
    VIS["bad"] = [h for h in VIS["bad"] if h[2] > now]
    VIS["next"] = now + 40
    did = False
    s = scr
    for _ in range(4):
        k = s.s
        skip = VIS["hold"] + VIS["bad"]
        cand = visitor_people(s)         # only figures standing on the visitors' ground
        bs = [p for p in cand if all(abs(p[0] - q[0]) > 20 * k or abs(p[1] - q[1]) > 20 * k for q in skip)]
        bs = [p for p in bs if not ((vis_fixed(p) or [0, 0, 0])[2] >= 2)]     # not a visitor: a building stands there
        if not bs:
            break
        p = bs[0]
        # a visitor still walking in cannot be opened - the tap would land on the house behind him.
        # Only a figure that stands still (same spot in a second look) is tapped.
        sleep(0.6)
        s = shot()
        again = [q for q in visitor_people(s) if abs(q[0] - p[0]) <= 4 * k and abs(q[1] - p[1]) <= 4 * k]
        if not again:
            VIS["next"] = now + 8
            break
        p = again[0]
        dbg(s, "v_tap_%d_%d" % (p[0], p[1]))
        if not safe_touch(p[0], p[1], s, "visitor"):
            VIS["bad"].append((p[0], p[1], now + 300))
            continue
        sleep(1.3)
        s2 = shot()
        v = s2.find("visitor_wait", 0.80)
        if not v:
            VIS["bad"].append((p[0], p[1], now + 300))       # nobody / something else stood there
            if s2.find("close_x", 0.78) or s2.find("shop_close", 0.78):
                log("a window opened instead of a visitor - closing it with the X")
                problem("visitor tap opened another window", "tap at %d,%d" % (p[0], p[1]), s2)
                vis_wrong(p)
            close_popups(s2)                                 # any window with a red X gets closed
            s = shot()
            if s.find("bakery_title", 0.72):
                close_bakery(bakery_pos(s) or (s.w / 2, s.h / 2))
                s = shot()
            continue
        res = visitor_dialog(s2, v)
        did = True
        if res == "hold":
            VIS["hold"].append((p[0], p[1], now + 240))      # look at this one again in 4 minutes
        sleep(1.2)
        s = shot()
        if s.find("visitor_wait", 0.80):
            close_popups(s)
            s = shot()
    return did


def red_x(scr):
    """Close button of ANY window - a red X on a yellow disc - found by its colours and shape, not by
    a stored picture, so it also works for event windows whose X is bigger or sits elsewhere.
    Returns (x, y) of its centre or None."""
    img, k = scr.img, scr.s
    b, g, r = [img[..., i].astype(np.int16) for i in range(3)]
    red = ((r > 185) & (g < 95) & (b < 95)).astype(np.uint8)
    yel = ((r > 225) & (g > 160) & (g < 235) & (b < 110)).astype(np.uint8)
    n, lab, st, _c = cv2.connectedComponentsWithStats(red, 8)
    best = None
    for i in range(1, n):
        x, y, w, h, a = [int(v) for v in st[i]]
        if not (22 * k <= w <= 64 * k and 22 * k <= h <= 64 * k and 0.75 < w / float(h) < 1.35):
            continue
        if not (0.30 < a / float(w * h) < 0.72):          # an X fills about half of its box
            continue
        m = (lab[y:y + h, x:x + w] == i)
        cy, cx = h // 2, w // 2
        q = max(2, int(min(w, h) * 0.14))
        centre = m[cy - q:cy + q, cx - q:cx + q].mean()
        edges = np.mean([m[0:2 * q, cx - q:cx + q].mean(), m[h - 2 * q:h, cx - q:cx + q].mean(),
                         m[cy - q:cy + q, 0:2 * q].mean(), m[cy - q:cy + q, w - 2 * q:w].mean()])
        corners = np.mean([m[0:2 * q, 0:2 * q].mean(), m[0:2 * q, w - 2 * q:].mean(),
                           m[h - 2 * q:, 0:2 * q].mean(), m[h - 2 * q:, w - 2 * q:].mean()])
        if centre < 0.9 or edges > 0.28 or corners < 0.36:
            continue                                      # not X-shaped
        p = int(max(w, h) * 0.2)
        y1, y2, x1, x2 = max(0, y - p), min(scr.h, y + h + p), max(0, x - p), min(scr.w, x + w + p)
        if yel[y1:y2, x1:x2].sum() / float((y2 - y1) * (x2 - x1) - a) < 0.45:
            continue                                      # no yellow disc around it
        if best is None or a > best[2]:
            best = (x + w / 2.0, y + h / 2.0, a)
    return (best[0], best[1]) if best else None


def close_popups(scr=None):
    """Close any window with a red X (Silo Full, event boards, barn...)."""
    for _ in range(4):
        scr = scr or shot()
        if scr.find("silo_full", 0.70):
            log("Silo Full popup -> will sell first")
            state["silo_full"] = True
            state["wheat"] = max(state.get("wheat", 0), 140)   # silo is full (~150) -> plenty to sell
            save_state()
        v = scr.find("visitor_wait", 0.80)
        if v:                                   # a visitor dialog is open
            if VISITOR_DEALS:
                visitor_dialog(scr, v)
            else:
                log("visitor dialog - pressing 'Wait a moment'")
                TOUCH.tap(int(v[0]), int(v[1]))   # known safe button (no selling, no diamonds)
                sleep(0.8)
            scr = None
            continue
        c = scr.find("continue_btn", 0.80)
        if c:                                   # Level Up and similar reward screens: "Continue" is safe
            log("'Continue' screen (level up / reward) - pressing Continue")
            TOUCH.tap(int(c[0]), int(c[1]))
            sleep(1.5)
            scr = None
            continue
        x = scr.find("close_x", 0.78) or scr.find("shop_close", 0.78) or red_x(scr)
        if not x:
            return False if _ == 0 else True
        safe_touch(x[0], x[1], scr, "close")
        sleep(0.6)
        scr = None
    return True


# ----------------------------------------------------------------- reconnect after LDPlayer restart / resolution change
def reconnect():
    """LDPlayer was restarted (e.g. resolution changed): wait for it, connect again, check the screen."""
    global dev
    log("lost connection to LDPlayer - waiting for it to come back...")
    import subprocess
    while True:
        try:
            if os.path.exists(ADB_EXE):
                subprocess.run([ADB_EXE, "connect", "127.0.0.1:5555"], timeout=15, creationflags=_NOWIN,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                connect_device(DEVICE)
            except Exception:
                connect_device("Android:///emulator-5554?touch_method=ADBTOUCH")
            dev = G.DEVICE
            w, h = dev.get_current_resolution()
            w, h = max(w, h), min(w, h)
            log("connected again - screen %dx%d" % (w, h))
            if abs(w / float(h) - 16 / 9.0) > 0.03:
                log("WARNING: %dx%d is not 16:9 - please use 960x540, 1280x720, 1600x900 or 1920x1080" % (w, h))
            # touch/screen helpers inside Airtest don't survive an emulator restart cleanly:
            # quit, and the guard starts a completely fresh bot in a few seconds
            log("LDPlayer is back - restarting the bot fresh (guard will start it)")
            os._exit(5)
            _fg["t"] = 0
            _cap["adb"] = False
            LAYOUT.clear()
            LAYOUT.update({"anchor": None, "t": 0})
            _tpl_cache.clear()
            return True
        except Exception as e:
            sleep(10)


def is_connection_error(e):
    t = repr(e).lower()
    return any(k in t for k in ("adb", "device", "connection", "socket", "broken pipe", "refused", "offline", "no screenshot"))


# ----------------------------------------------------------------- restart Hay Day
health = {"progress": time.time(), "fails": 0, "away_since": None}


def progress():
    health["progress"] = time.time()
    health["fails"] = 0


def failed():
    health["fails"] += 1


def farm_loaded(scr):
    """The farm screen is up when the blue level star (top left) and the gold coin counter (top right) show."""
    h, w = scr.h, scr.w
    a = scr.img[:int(h * 0.16), :int(w * 0.12)].reshape(-1, 3).astype(np.int16)
    blue = ((a[:, 0] > 190) & (a[:, 2] < 120) & (a[:, 1] > 90) & (a[:, 1] < 210)).mean()
    c = scr.img[:int(h * 0.12), int(w * 0.70):int(w * 0.92)].reshape(-1, 3).astype(np.int16)
    coin = ((c[:, 2] > 215) & (c[:, 1] > 180) & (c[:, 0] < 90)).mean()
    return blue > 0.04 and coin > 0.01


def notify(msg):
    """Show a message on the emulator (notification banner) and in the log."""
    log(msg)
    try:
        m = msg.replace('"', "'")
        dev.shell('cmd notification post -S bigtext -t "HayDay Bot" hdbot "%s"' % m)
    except Exception:
        pass


def launch_hayday():
    """Open Hay Day the way the app icon does."""
    try:
        act = (dev.shell("cmd package resolve-activity --brief %s | tail -n 1" % HAYDAY_PKG) or "").strip()
        if "/" in act:
            dev.shell("am start -n %s" % act)
        else:
            dev.shell("monkey -p %s -c android.intent.category.LAUNCHER 1" % HAYDAY_PKG)
        log("opening Hay Day", act if "/" in act else "(monkey)")
    except Exception as e:
        log("could not open Hay Day:", repr(e))


def restart_hayday(reason):
    """Close Hay Day completely and open it again (like swiping it away and tapping its icon)."""
    log("RESTARTING Hay Day - %s" % reason)
    step("restart", reason=reason.replace(" ", "_"))
    try:
        dev.shell("am force-stop %s" % HAYDAY_PKG)
        sleep(2)
    except Exception as e:
        log("restart failed:", repr(e))
        return False
    launch_hayday()
    _fg["t"] = 0
    t0 = time.time()
    last_launch = time.time()
    front_since = None
    loaded = False
    while time.time() - t0 < 150:             # loading screen: touch nothing, just watch
        sleep(2)
        _fg["t"] = 0
        if not hayday_in_front():
            if time.time() - last_launch > 20:  # launcher still in front - open it again
                launch_hayday()
                last_launch = time.time()
            continue
        scr = shot()
        if farm_loaded(scr):
            loaded = True
            break
        if scr.find("close_x", 0.78):          # a news / reward window on top of the loaded farm
            loaded = True
            break
    if not loaded:
        log("farm did not finish loading in time - continuing carefully")
    notify("Farm loaded - bot starts in 5 seconds")
    for i in range(5, 0, -1):
        log("starting in %d..." % i)
        sleep(1)
    close_popups()                             # daily reward / news / achievement windows
    close_popups()
    LAYOUT.clear()
    LAYOUT.update({"anchor": None, "t": 0})
    zoom_out(force=True)
    health["progress"] = time.time()
    health["fails"] = 0
    health["away_since"] = None
    log("Hay Day is back - continuing")
    return True


def check_health():
    """Restart Hay Day when it has crashed, left the screen, or the bot is stuck."""
    if not hayday_in_front():
        _fg["t"] = 0
        if health["away_since"] is None:
            health["away_since"] = time.time()
        elif time.time() - health["away_since"] > 20:
            launch_hayday()                     # just bring it back first
            sleep(10)
            _fg["t"] = 0
            if not hayday_in_front():
                restart_hayday("Hay Day is not on screen")
            else:
                health["away_since"] = None
                zoom_out(force=True)
        return False
    health["away_since"] = None
    if time.time() - health["progress"] > STUCK_MINUTES * 60:
        restart_hayday("nothing worked for %d minutes" % STUCK_MINUTES)
    elif health["fails"] >= 6:
        restart_hayday("6 failed actions in a row")
    return True


# ----------------------------------------------------------------- zoom
def view_score(scr):
    shop = scr.find("shop_stall", 0.68)
    field = int(scr.ripe_mask().sum() + scr.soil_mask().sum())
    return (100000 if shop else 0) + min(field, 50000), shop is not None, field


def view_ok(scr):
    """Shop, fields AND the red puppet must be on screen (an open tool menu may hide the puppet)."""
    sc, shop, field = view_score(scr)
    if not (shop and field > 400 * scr.s * scr.s):
        return False
    if puppet_pos(scr):
        return True
    return bool(scr.find("sickle2", 0.75) or scr.find("sickle", 0.75) or seed_menu_open(scr))


def seed_badge(scr, h):
    """True when the wheat icon `h` carries the seed menu's own count label (cream box with dark
    digits, just left of the icon). Every farm shows it, whatever other crops are in the menu."""
    k = scr.s
    cx, cy = int(h[0]), int(h[1])
    x1, x2, y1, y2 = cx - int(82 * k), cx - int(28 * k), cy - int(27 * k), cy + int(5 * k)
    if x1 < 0 or y1 < 0 or x2 > scr.w or y2 > scr.h:
        return False
    p = scr.img[y1:y2, x1:x2].astype(np.int16)
    b, g, r = p[..., 0], p[..., 1], p[..., 2]
    cream = ((r > 225) & (g > 215) & (b > 175) & (r - b < 70)).mean()
    dark = ((r < 110) & (g < 100) & (b < 100)).mean()
    return cream >= 0.50 and dark >= 0.03


def seed_count(scr, h):
    """The number on the wheat seed's count label in the open seed menu: how much wheat there
    really is. Read from the game itself, so the bot never has to guess its seed stock."""
    k = scr.s
    cx, cy = int(h[0]), int(h[1])
    x1, x2, y1, y2 = cx - int(86 * k), cx - int(24 * k), cy - int(31 * k), cy + int(9 * k)
    if x1 < 0 or y1 < 0 or x2 > scr.w or y2 > scr.h:
        return None
    return read_number(scr.img[y1:y2, x1:x2], dark=True)


def seed_menu_open(scr, thr=0.66):
    """The seed menu is on screen: returns the wheat icon, else None. It is known by the wheat icon
    with its count label - not by any other crop, because which crops a farm has (and how they
    look: owned, locked, with a hint arrow over them) differs from farm to farm."""
    for h in scr.find_all("seed_wheat", thr):
        if seed_badge(scr, h):
            return h
    if scr.find("seed_corn", 0.70):
        return scr.find("seed_wheat", thr)
    return None


def recenter():
    """Shop is on screen but the puppet/fields are cut off at an edge: put the shop at the
    left-middle of the screen - the puppet and all fields are then in view."""
    for _ in range(3):
        scr = shot()
        if view_ok(scr):
            return fit_view(scr)
        shop = scr.find("shop_stall", 0.68)
        if not shop:
            break
        dx = (scr.w * 0.22 - shop[0]) / scr.w
        dy = (scr.h * 0.42 - shop[1]) / scr.h
        log("shop seen but puppet/fields cut off - moving the view (%+d%%, %+d%%)" % (dx * 100, dy * 100))
        pan(max(-0.35, min(0.35, dx)), max(-0.35, min(0.35, dy)))
    return zoom_out(force=True)


def pan(dx, dy):
    """Drag the map. dx/dy are fractions of the screen (positive = drag right/down)."""
    if not hayday_in_front():
        return
    w, h = dev.get_current_resolution()
    a = (int(w * 0.5), int(h * 0.45))
    b = (int(w * (0.5 + dx)), int(h * (0.45 + dy)))
    TOUCH.swipe(a, b, duration=0.35)
    sleep(0.6)


def fit_view(scr=None, tries=3):
    """Move the map so the roadside shop and every field sit in the middle of the screen."""
    for _ in range(tries):
        scr = scr or shot()
        shop = scr.find("shop_stall", 0.68)
        path = sweep(scr)                       # the wheat fields next to the puppet
        if shop is None or not path:
            return scr
        xs = [p[0] for p in path]
        ys = [p[1] for p in path]
        x1 = min(shop[3][0], min(xs)); x2 = max(shop[3][2], max(xs))
        y1 = min(shop[3][1], min(ys)); y2 = max(shop[3][3], max(ys))
        cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        dx = (scr.w * 0.50 - cx) / scr.w
        dy = (scr.h * 0.52 - cy) / scr.h
        if abs(dx) < 0.06 and abs(dy) < 0.06:
            return scr
        dx, dy = max(-0.3, min(0.3, dx)), max(-0.3, min(0.3, dy))
        log("centering shop + fields (move %+d%%, %+d%%)" % (dx * 100, dy * 100))
        pan(dx, dy)
        scr = None
    return shot()


def zoom_out(force=False):
    scr = shot()
    if view_ok(scr) and not force:
        return fit_view(scr)
    if not view_ok(scr) and close_popups(scr):       # a window (event advert...) hides the farm: close it first
        sleep(0.5)
        scr = shot()
        if view_ok(scr) and not force:
            return fit_view(scr)
    for i in range(5):
        if not hayday_in_front():
            return shot()
        log("zooming out (%d)" % (i + 1))
        try:
            TOUCH.pinch_in()
        except Exception as e:
            log("pinch not available (%s) - zoom out by hand once" % e)
            break
        sleep(0.8)
        scr = shot()
        if view_ok(scr) and not force:
            return fit_view(scr)
    if view_ok(scr):
        return fit_view(scr)
    # shop visible but fields cut off: move the shop to the left-middle, fields come into view
    for _ in range(2):
        shop = scr.find("shop_stall", 0.68)
        if not shop or view_ok(scr):
            break
        dx = (scr.w * 0.22 - shop[0]) / scr.w
        dy = (scr.h * 0.40 - shop[1]) / scr.h
        log("shop seen - moving it to the left so the fields show (%+d%%, %+d%%)" % (dx * 100, dy * 100))
        pan(max(-0.35, min(0.35, dx)), max(-0.35, min(0.35, dy)))
        scr = shot()
    if view_ok(scr):
        return fit_view(scr)
    # search for the farm by dragging the map around, keep moves that help
    best = view_score(scr)[0]
    moves = [(0, -0.30), (0.25, 0), (0.25, -0.25), (0, -0.30), (-0.25, 0),
             (0, 0.30), (0.25, 0), (-0.25, -0.25), (0, 0.30)]
    for dx, dy in moves:
        pan(dx, dy)
        scr = shot()
        if view_ok(scr):
            log("farm found after panning")
            return fit_view(scr)
        sc = view_score(scr)[0]
        if sc < best:
            pan(-dx, -dy)            # that made it worse - go back
        else:
            best = sc
    problem("view lost")
    return shot()


# ----------------------------------------------------------------- harvest
def harvest(scr):
    ripe = scr.blobs(scr.ripe_mask(), 350)
    if not ripe:
        return 0
    rm = scr.ripe_mask().astype(np.float32)
    k = max(9, int(21 * scr.s)) | 1
    dens = cv2.boxFilter(rm, -1, (k, k))
    y, x = np.unravel_index(np.argmax(dens), dens.shape)
    c = (int(x), int(y))
    if not safe_touch(c[0], c[1], scr, "ripe field"):
        return 0
    sleep(0.35)
    s2 = shot()
    sk = s2.find("sickle", 0.70) or s2.find("sickle2", 0.70)
    if not sk:
        failed()
        log("no sickle appeared")
        close_popups(s2)
        return 0
    masks = [b[2] for b in s2.blobs(s2.ripe_mask(), 350)]
    path = zigzag(masks, s2)
    # grab the sickle by its handle (upper-left part of the template)
    x1, y1, x2, y2 = sk[3]
    grab = (x1 + (x2 - x1) * 0.30, y1 + (y2 - y1) * 0.30)
    drag_path([grab] + path)
    n = len(ripe)
    state["wheat"] = min(150, state.get("wheat", 0) + 2 * max(1, len(path) // 6))
    save_state()
    log("harvested ~%d spots" % len(path))
    progress()
    sleep(0.5)
    s3 = shot()
    if s3.find("silo_full", 0.70):
        close_popups(s3)
        return -1
    return n


# ----------------------------------------------------------------- plant
def fill_ratio(blob):
    st = blob[0]
    if st[cv2.CC_STAT_AREA] > 2000:
        return 1.0
    return st[cv2.CC_STAT_AREA] / float(st[cv2.CC_STAT_WIDTH] * st[cv2.CC_STAT_HEIGHT] + 1)


def growing_mask(scr):
    return scr._raw_grow() * scr.farm()


def best_empty_spot(scr, avoid=()):
    """Point that is surrounded by bare soil only (no ripe / growing crop)."""
    soil = scr.soil_mask().astype(np.float32)
    k = max(9, int(15 * scr.s)) | 1
    dens = cv2.boxFilter(soil, -1, (k, k))
    busy = cv2.dilate(scr.ripe_mask() | growing_mask(scr), np.ones((9, 9), np.uint8))
    dens[busy > 0] = 0
    r = int(45 * scr.s)
    for ax, ay in avoid:                      # spots that did not open the seed menu
        dens[max(0, ay - r):ay + r, max(0, ax - r):ax + r] = 0
    y, x = np.unravel_index(np.argmax(dens), dens.shape)
    if dens[y, x] < 0.60:
        log("no clearly empty field (best %.2f)" % dens[y, x])
        dbg(scr, "plant_noempty")
        return None
    return int(x), int(y)


def plant(scr):
    empty = [b for b in scr.blobs(scr.soil_mask(), 500) if fill_ratio(b) > 0.30]
    if not empty:
        return 0
    seed = None
    tried = []
    for attempt in range(3):
        c = best_empty_spot(scr, tried)
        if c is None:
            return 0
        if not safe_touch(c[0], c[1], scr, "empty field"):
            return 0
        sleep(0.4)
        s2 = shot()
        # wheat seed: best match near the field we tapped (menu opens around it)
        near = 260 * s2.s
        for h in s2.find_all("seed_wheat", 0.60):
            if abs(h[0] - c[0]) < near and abs(h[1] - c[1]) < near:
                corn = s2.find("seed_corn", 0.60, region=h[3])
                if corn and corn[2] >= h[2]:
                    continue
                seed = h
                break
        if seed:
            break
        log("seed menu did not open at", c, "- trying another plot")
        dbg(s2, "plant_noseed")
        close_popups(s2)
        tried.append(c)
        scr = shot()
    if not seed:
        return 0
    # make sure we are not grabbing corn or a '+' button
    for x1, y1, x2, y2, n in s2.danger_boxes():
        if x1 <= seed[0] <= x2 and y1 <= seed[1] <= y2:
            log("wheat seed overlaps", n, "- skip")
            return 0
    masks = [b[2] for b in s2.blobs(s2.soil_mask(), 500) if fill_ratio(b) > 0.30]
    path = zigzag(masks, s2)
    drag_path([(seed[0], seed[1])] + path)
    used = max(1, len(path) // 6)
    state["wheat"] = max(0, state.get("wheat", 0) - used)
    save_state()
    log("planted ~%d spots" % len(path))
    progress()
    sleep(0.4)
    return len(empty)


# ----------------------------------------------------------------- field grid (v3)
LAYOUT = {"anchor": None, "lines": None, "t": 0}


def puppet_pos(scr):
    h = scr.find("puppet", 0.62)
    return (h[0], h[1]) if h else None


def field_mask(scr):
    """All field plots whatever their state (empty / growing / ripe)."""
    m = (scr._raw_soil() | scr._raw_ripe() | scr._raw_grow()) * scr.play_area()
    k = max(5, int(9 * scr.s))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))     # fill the plots
    ko = max(7, int(15 * scr.s))
    return cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((ko, ko), np.uint8))  # cut thin bridges (fences, road edges)


def draw_path(scr, path, name):
    """Debug picture: the sweep drawn on the screen (debug folder)."""
    try:
        os.makedirs(DBG_DIR, exist_ok=True)
        im = scr.img.copy()
        pts = np.array([[int(x), int(y)] for x, y in path], np.int32)
        cv2.polylines(im, [pts], False, (255, 0, 255), 1)
        cv2.circle(im, tuple(int(v) for v in pts[0]), 7, (0, 0, 255), 2)
        cv2.imwrite(os.path.join(DBG_DIR, name), im, [cv2.IMWRITE_JPEG_QUALITY, 80])
    except Exception:
        pass


def learn_layout(scr, fm=None, pup=None):
    """Find the field blocks, their long axis (columns) and short axis (rows),
    and build one snake-shaped sweep that crosses every plot."""
    if fm is None:
        fm = field_mask(scr)
    n, lab, st, cen = cv2.connectedComponentsWithStats(fm, 8)
    if pup is None:
        pup = puppet_pos(scr)
    ref0 = np.array(pup if pup else (scr.w * 0.4, scr.h * 0.6), np.float32)
    big = [i for i in range(1, n) if st[i, cv2.CC_STAT_AREA] >= 1200 * scr.s * scr.s]
    if not big:
        return False
    # the field next to the puppet, plus any block touching it (fields are side by side);
    # chicken pens, paths etc. further away are left out
    dist_to = {}
    for i in big:
        ys, xs = np.where(lab == i)
        dist_to[i] = np.min(np.hypot(xs - ref0[0], ys - ref0[1]))
    close = [i for i in big if dist_to[i] < 260 * scr.s] or big
    main = max(close, key=lambda i: st[i, cv2.CC_STAT_AREA])   # the big field block near the puppet
    keep = [main]
    main_area = st[main, cv2.CC_STAT_AREA]
    sel = (lab == keep[0]).astype(np.uint8)
    changed = True
    while changed:
        changed = False
        dt = cv2.distanceTransform(1 - sel, cv2.DIST_L2, 3)
        for i in big:
            if i not in keep and st[i, cv2.CC_STAT_AREA] >= 0.15 * main_area and dt[lab == i].min() < 35 * scr.s:
                keep.append(i)
                sel |= (lab == i).astype(np.uint8)
                changed = True
    world = scr.h / 540.0                       # the farm itself scales with screen height
    plots = sum(st[i, cv2.CC_STAT_AREA] for i in keep) / (550.0 * world * world)
    LAYOUT["plots"] = int(round(min(plots, 60)))
    blocks = []
    for i in keep:
        ys, xs = np.where(lab == i)
        pts = np.stack([xs, ys], 1).astype(np.float32)
        mean = pts.mean(0)
        cov = np.cov((pts - mean).T)
        w, v = np.linalg.eigh(cov)
        e1 = v[:, 1]                       # long axis of the block
        e2 = np.array([-e1[1], e1[0]])     # across the rows
        a = (pts - mean) @ e1
        b = (pts - mean) @ e2
        sp = 9 * scr.s                     # line spacing: about 3 sweeps per plot row
        step = 14 * scr.s
        lines = []
        bb = b.min() + sp * 0.3
        while bb <= b.max():
            sel = np.abs(b - bb) < sp * 0.6
            if sel.sum() > 10:
                a0, a1 = np.percentile(a[sel], 1) - 6 * scr.s, np.percentile(a[sel], 99) + 6 * scr.s
                seg = []
                aa = a0
                while aa <= a1 + 0.1:
                    q = mean + e1 * aa + e2 * bb
                    seg.append((float(q[0]), float(q[1])))
                    aa += step
                q = mean + e1 * a1 + e2 * bb
                seg.append((float(q[0]), float(q[1])))
                lines.append(seg)
            bb += sp
        if lines:
            blocks.append(lines)
    if not blocks:
        return False
    ref = np.array(pup if pup else (0, scr.h), np.float32)
    # start with the block / corner closest to the puppet
    def corner_dist(lines):
        ends = [lines[0][0], lines[0][-1], lines[-1][0], lines[-1][-1]]
        return min(np.hypot(*(np.array(e) - ref)) for e in ends)
    blocks.sort(key=corner_dist)
    path = []
    for lines in blocks:
        cur = np.array(path[-1] if path else ref)
        ends = {"fs": lines[0][0], "fe": lines[0][-1], "ls": lines[-1][0], "le": lines[-1][-1]}
        best = min(ends, key=lambda k: np.hypot(*(np.array(ends[k]) - cur)))
        if best[0] == "l":
            lines = lines[::-1]
        flip = best[1] == "e"
        for i, seg in enumerate(lines):
            seg = seg[::-1] if (i % 2 == 0) == flip else seg
            path += seg
    LAYOUT["path"] = path
    LAYOUT["t"] = time.time()
    sig = (len(blocks), sum(len(l) for l in blocks), LAYOUT.get("plots", 0))
    if LIVE_FIELD:                         # read from every picture: only report a real change of the field
        sig = (len(blocks), int(round(LAYOUT.get("plots", 0) / 5.0)))
    if sig != LAYOUT.get("sig"):
      LAYOUT["sig"] = sig
      log("field grid learned: %d blocks, %d sweep lines, %d points, ~%d plots%s" % (
        len(blocks), sum(len(l) for l in blocks), len(path), LAYOUT.get("plots", 0), "" if pup else " (puppet not seen)"))
    return True


LOCK_FILE = os.path.join(HERE, "field_lock.png")


def load_lock(scr):
    """Bring back the exact field outline saved by an earlier run."""
    try:
        lk = state.get("lock")
        if not lk or lk.get("v") != 4 or not os.path.exists(LOCK_FILE) or lk.get("w") != scr.w or lk.get("h") != scr.h:
            return False
        m = cv2.imread(LOCK_FILE, cv2.IMREAD_GRAYSCALE)
        if m is None or m.shape != (scr.h, scr.w):
            return False
        blk = (m > 127).astype(np.uint8)
        LAYOUT.update({"acc": blk, "anchor": tuple(lk["anchor"]), "d0": lk.get("d0"), "locked": True,
                       "lock_area": lk.get("area"), "path": None, "sig": None})
        log("exact field outline loaded from the last run")
        return True
    except Exception:
        return False


def shop_dist(scr, pup):
    """Distance puppet <-> roadside shop on screen: tells how far the view is zoomed."""
    sh = scr.find("shop_stall", 0.68)
    if not sh or not pup:
        return None
    return float(np.hypot(sh[0] - pup[0], sh[1] - pup[1]))


LIVE_FIELD = True      # read the field afresh from every picture (no stored outline) - works on any farm
LIVE_KEEP = 600        # seconds the fullest sweep seen is kept (a field does not shrink by itself)


def live_sweep(scr, pup):
    """The sweep over the field AS IT IS IN THIS PICTURE: the block of plots next to the puppet,
    whatever their state (bare, growing, ripe - also mixed). Nothing is remembered from other
    farms or field shapes, so a changed field or another account cannot make the sweep miss rows
    or run over the road.
    A field can only be seen SMALLER than it is (flying stars after a harvest, fog, a popup
    closing, a tool menu) - never bigger. So the fullest sweep of the last 3 minutes is kept and
    used whenever the present picture shows clearly less of the field; it is dropped when it gets
    old or when the zoom has changed."""
    menu = scr.find("sickle2", 0.75) or scr.find("sickle", 0.75) or seed_menu_open(scr)
    best = LAYOUT.get("live")                         # (path, puppet, plots, time, shop distance)
    now = time.time()
    def moved(lv):
        dx, dy = pup[0] - lv[1][0], pup[1] - lv[1][1]
        return [(int(x + dx), int(y + dy)) for x, y in lv[0]]
    if best and now - best[3] > LIVE_KEEP:
        best = None
    if menu:
        return moved(best) if best else None
    d = shop_dist(scr, pup)
    if best and d and best[4] and abs(d / best[4] - 1.0) > 0.04:
        best = None                                   # zoom changed: the kept sweep no longer fits
    if not learn_layout(scr, field_mask(scr), pup):
        return moved(best) if best else None
    path = [(int(x), int(y)) for x, y in LAYOUT["path"]]
    plots = LAYOUT.get("plots", 0)
    if best and plots < best[2]:
        # Less field than in an earlier picture = part of it is hidden right now (drifting haze,
        # stars, young wheat that hardly shows). Even a little less matters: a sweep planned on
        # 90% of the field leaves the front plots standing. So the fullest sweep is always used.
        if plots < 0.88 * best[2]:
            LAYOUT["plots"] = best[2]
        use = moved(best)
    else:
        if not best or plots >= best[2]:
            LAYOUT["live"] = (path, pup, plots, now, d)
        use = path
    LAYOUT.update({"anchor": pup, "zoom": 1.0, "on_field": 1.0, "locked": False, "good": (scr.img, use)})
    return use


def sweep(scr):
    """The sweep over every plot, placed relative to the puppet.
    Field shapes seen over time are merged, so plots hidden by growing crops,
    the sickle or a popup still get covered once they have been seen once."""
    pup = puppet_pos(scr)
    if pup is None:                     # puppet hidden (popup, sickle, menu) - don't guess
        return None
    if LIVE_FIELD:
        return live_sweep(scr, pup)
    if LAYOUT.get("acc") is None:
        load_lock(scr)
    if LAYOUT.get("locked") and LAYOUT.get("acc") is not None and LAYOUT.get("anchor"):
        # The exact field outline is known (taken on bare soil, kept on disk). It is not measured
        # again from every picture - drifting fog and tall wheat made those measurements wrong.
        a = LAYOUT["anchor"]
        menu = scr.find("sickle2", 0.75) or scr.find("sickle", 0.75) or seed_menu_open(scr)
        if not LAYOUT.get("path"):
            learn_layout(scr, LAYOUT["acc"], a)
        if not LAYOUT.get("path"):
            return None
        zoom = 1.0
        d0, d1 = LAYOUT.get("d0"), (None if menu else shop_dist(scr, pup))
        if d0 and d1 and d0 > 60 and 0.7 < d1 / d0 < 1.4 and abs(d1 / d0 - 1.0) > 0.03:
            zoom = d1 / d0
        LAYOUT["zoom"] = zoom
        LAYOUT["on_field"] = 1.0
        path = [(int(pup[0] + (x - a[0]) * zoom), int(pup[1] + (y - a[1]) * zoom)) for x, y in LAYOUT["path"]]
        if not menu:
            LAYOUT["good"] = (scr.img, path)
        return path
    fm = field_mask(scr)
    # Field map by VOTING: a spot counts as field only when most looks agree. One odd picture
    # (shop closing, flying stars, an open tool menu, a wrong puppet match) can no longer add
    # fake field area - that is what sent the sweep out towards the truck.
    votes, nv, a = LAYOUT.get("votes"), LAYOUT.get("nv", 0), LAYOUT.get("anchor")
    acc = LAYOUT.get("acc")
    menu = scr.find("sickle2", 0.75) or scr.find("sickle", 0.75) or seed_menu_open(scr)
    if votes is None or a is None or votes.shape != fm.shape:
        votes, nv, a = fm.astype(np.float32), 1.0, pup
        LAYOUT["d0"] = shop_dist(scr, pup)
        grew = True
    elif menu and acc is not None:
        grew = False                                   # a tool menu covers part of the field: don't learn from it
    else:
        dx, dy = a[0] - pup[0], a[1] - pup[1]          # move today's mask into the stored frame
        M = np.float32([[1, 0, dx], [0, 1, dy]])
        cur = cv2.warpAffine(fm, M, (fm.shape[1], fm.shape[0]))
        locked = bool(LAYOUT.get("locked"))
        if locked:
            overlap = (cur & acc).sum() / float(acc.sum() + 1)       # is the locked field still where it was?
        else:
            overlap = (cur & acc).sum() / float(max(cur.sum(), acc.sum()) + 1)
        if locked and overlap >= 0.45:
            LAYOUT["odd"] = 0
            grew = False
        elif overlap < (0.45 if locked else 0.5):
            LAYOUT["odd"] = LAYOUT.get("odd", 0) + 1
            if LAYOUT["odd"] >= 4:                     # really a new view/zoom: start the map again
                votes, nv, a = fm.astype(np.float32), 1.0, pup
                LAYOUT["d0"] = shop_dist(scr, pup)
                LAYOUT["odd"] = 0
                grew = True
            else:
                grew = False                           # one odd picture: ignore it
        else:
            LAYOUT["odd"] = 0
            votes += cur
            nv += 1.0
            if nv > 40:
                votes *= 0.5
                nv *= 0.5
            grew = None
    new_acc = (votes >= max(1.0, 0.5 * nv)).astype(np.uint8)
    if grew is True:
        LAYOUT["lock_logged"] = False
        LAYOUT["locked"] = False                       # new view: the old footprint is void
    if grew is None:
        diff = int((new_acc != acc).sum())
        grew = (not LAYOUT.get("locked")) and diff > 0.04 * int(acc.sum()) + 50
    if acc is None or grew:
        acc = new_acc
    # The exact footprint: right after a harvest every plot is bare soil - no tall wheat hiding the
    # ground, so this is the true outline of the field. Take the grid from that picture and keep it.
    if not menu and acc is not None and not LAYOUT.get("locked"):
        n_, lab_, st_, _c = cv2.connectedComponentsWithStats(fm, 8)
        dxa, dya = a[0] - pup[0], a[1] - pup[1]
        ids = set()
        for x, y in (LAYOUT.get("path") or [])[::4]:
            xx, yy = int(x - dxa), int(y - dya)
            if 0 <= xx < fm.shape[1] and 0 <= yy < fm.shape[0] and lab_[yy, xx]:
                ids.add(int(lab_[yy, xx]))
        if ids:
            blk = np.isin(lab_, list(ids)).astype(np.uint8)
            soil = (scr.soil_mask() > 0) & (blk > 0)
            busy = ((scr.ripe_mask() | growing_mask(scr)) > 0) & (blk > 0)
            area, ref_area = float(blk.sum()), float(acc.sum())
            if area > 0 and soil.sum() > 0.45 * area and busy.sum() < 0.03 * area and 0.6 * ref_area < area < 1.5 * ref_area:
                M = np.float32([[1, 0, dxa], [0, 1, dya]])
                acc = cv2.warpAffine(blk, M, (blk.shape[1], blk.shape[0]))
                LAYOUT["locked"] = True
                LAYOUT["sig"] = None
                log("field is bare soil - exact field outline taken and locked")
                grew = True
    LAYOUT.update({"votes": votes, "nv": nv, "anchor": a, "acc": acc})
    if grew or not LAYOUT.get("path"):
        learn_layout(scr, acc, a)
        LAYOUT["anchor"] = a
    if not LAYOUT.get("path"):
        return None
    dx, dy = pup[0] - a[0], pup[1] - a[1]
    zoom = 1.0
    d0, d1 = LAYOUT.get("d0"), (None if menu else shop_dist(scr, pup))
    if d0 and d1 and d0 > 60 and 0.75 < d1 / d0 < 1.33 and abs(d1 / d0 - 1.0) > 0.03:
        zoom = d1 / d0                                 # the view is zoomed differently than when the grid was taken
    LAYOUT["zoom"] = zoom
    path = [(int(pup[0] + (x - a[0]) * zoom), int(pup[1] + (y - a[1]) * zoom)) for x, y in LAYOUT["path"]]
    if not menu and not LAYOUT.get("locked"):
        path = align_path(scr, path, fm)
    if grew:
        draw_path(scr, path, "grid_latest.jpg")
    if not menu:
        LAYOUT["good"] = (scr.img, path)
    return path


def cam_move(img_a, img_b):
    """How the game camera moved between two pictures: a 2x3 matrix (shift + zoom), or None.
    Hay Day slides AND zooms the map by itself when a sickle / seed menu opens. A sweep planned
    on the picture before the tap is then 15-40 px off the field: front rows are missed and the
    far end runs out towards the truck. Measured by finding many small pieces of picture A in B."""
    try:
        a = cv2.cvtColor(cv2.resize(img_a, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        b = cv2.cvtColor(cv2.resize(img_b, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        if a.shape != b.shape:
            return None
        h, w = a.shape
        ps, sr = 32, 64
        src, dst = [], []
        for cy in range(ps // 2 + 4, h - ps // 2 - 4, 22):
            for cx in range(ps // 2 + 4, w - ps // 2 - 4, 26):
                t = a[cy - ps // 2:cy + ps // 2, cx - ps // 2:cx + ps // 2]
                if t.std() < 14:
                    continue
                x1, y1 = max(0, cx - ps // 2 - sr), max(0, cy - ps // 2 - sr)
                win = b[y1:min(h, cy + ps // 2 + sr), x1:min(w, cx + ps // 2 + sr)]
                res = cv2.matchTemplate(win, t, cv2.TM_CCOEFF_NORMED)
                _, mx, _, loc = cv2.minMaxLoc(res)
                if mx > 0.78:
                    src.append((cx * 2.0, cy * 2.0))
                    dst.append(((x1 + loc[0] + ps // 2) * 2.0, (y1 + loc[1] + ps // 2) * 2.0))
        if len(src) < 8:
            return None
        M, inl = cv2.estimateAffinePartial2D(np.array(src, np.float32), np.array(dst, np.float32),
                                             method=cv2.RANSAC, ransacReprojThreshold=4.0)
        if M is None or inl is None or int(inl.sum()) < 8:
            return None
        sc = float(np.hypot(M[0, 0], M[1, 0]))
        if not (0.8 < sc < 1.25) or abs(M[1, 0]) > 0.05:
            return None
        return M
    except Exception:
        return None


def move_path(path, M):
    pts = np.array(path, np.float32)
    out = pts @ M[:, :2].T + M[:, 2]
    return [(float(x), float(y)) for x, y in out]


def move_size(M, w=960, h=540):
    """Largest movement (px) the matrix makes anywhere near the middle of the screen."""
    c = np.array([[w * 0.3, h * 0.3], [w * 0.7, h * 0.3], [w * 0.5, h * 0.7]], np.float32)
    return float(np.abs(c @ M[:, :2].T + M[:, 2] - c).max())


def bare_soil_mask(scr):
    """Bare field soil, also when a light winter fog lies over it (colours washed out towards white).
    Roads are left out: they are smooth, field soil has furrows."""
    b, g, r = [scr.img[:, :, i].astype(np.float32) for i in range(3)]
    gray = cv2.cvtColor(scr.img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    k = max(5, int(9 * scr.s)) | 1
    mu = cv2.blur(gray, (k, k))
    sd = np.sqrt(np.maximum(cv2.blur(gray * gray, (k, k)) - mu * mu, 0))
    m = ((r >= 128) & (r <= 218) & (g >= 58) & (g <= 135) & (r / (g + 1) >= 1.42) & (g / (b + 1) >= 1.3)
         & (sd >= 8)).astype(np.uint8) * scr.play_area()
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
    ko = max(7, int(15 * scr.s))
    return cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((ko, ko), np.uint8))


def solid_part(mask, scr):
    """Keep only the solid body of a field shape: thin arms sticking out of it (a strip of road,
    a truck, a menu arrow) are cut off, and only the biggest piece is kept."""
    ko = max(9, int(19 * scr.s)) | 1
    m = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((ko, ko), np.uint8))
    n, lab, st, _c = cv2.connectedComponentsWithStats(m, 8)
    if n <= 1:
        return m
    big = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
    return (lab == big).astype(np.uint8)


def lock_outline(scr, p0):
    """Called when the game has just shown the seed menu: the field is bare soil right now, so its
    outline in this picture is exact (no tall wheat covering the ground). Build the grid from it
    and keep it. Returns the new sweep for this picture, or None."""
    if LIVE_FIELD:
        return None                                  # no stored outline: the field is read from every picture
    pup = puppet_pos(scr)
    if pup is None or p0 is None:
        return None
    if (seed_menu_open(scr) or scr.find("seed_wheat", 0.66) or scr.find("sickle2", 0.75)
            or scr.find("sickle", 0.75)):
        # a tool menu left open is lying over the field in this picture: the plots under it do not
        # look like soil, so the outline would be taken without them and those plots were then
        # never cut again (this is how the app lost the front plots). Wait for a clean picture.
        return None
    fm = bare_soil_mask(scr)
    crop = ((scr.ripe_mask() > 0) | (growing_mask(scr) > 0)).astype(np.uint8)
    if crop.any():
        # a plot that was missed still carries wheat: it belongs to the field too. Without this the
        # outline was taken without that plot and the sweep could never reach it again.
        kc = max(5, int(13 * scr.s)) | 1
        near_soil = cv2.dilate(fm, np.ones((kc, kc), np.uint8))
        nc, labc, stc, _cc = cv2.connectedComponentsWithStats(crop, 8)
        for i in range(1, nc):
            blob = labc == i
            if stc[i, cv2.CC_STAT_AREA] >= 150 * scr.s * scr.s and (near_soil[blob] > 0).mean() > 0.15:
                fm = fm | cv2.dilate(blob.astype(np.uint8), np.ones((kc, kc), np.uint8))
    n_, lab_, st_, _c = cv2.connectedComponentsWithStats(fm, 8)
    x0, y0 = int(p0[0]), int(p0[1])
    best, bd = None, 1e9
    for i in range(1, n_):
        if st_[i, cv2.CC_STAT_AREA] < 1200 * scr.s * scr.s:
            continue
        ys, xs = np.where(lab_ == i)
        d = float(np.min(np.hypot(xs - x0, ys - y0)))
        if d < bd:
            best, bd = i, d
    if best is None or bd > 40 * scr.s:
        return None
    blk = (lab_ == best).astype(np.uint8)
    dtb = cv2.distanceTransform(1 - blk, cv2.DIST_L2, 3)
    for i in range(1, n_):                           # pieces of the same field cut off by a streak of fog
        if i != best and st_[i, cv2.CC_STAT_AREA] >= 600 * scr.s * scr.s and dtb[lab_ == i].min() < 28 * scr.s:
            blk |= (lab_ == i).astype(np.uint8)
    kk = max(9, int(29 * scr.s)) | 1
    blk = cv2.morphologyEx(blk, cv2.MORPH_CLOSE, np.ones((kk, kk), np.uint8))      # fill holes / bridge the pieces
    blk = solid_part(blk, scr)
    area = float(blk.sum())
    if area < 5000 * scr.s * scr.s:
        return None
    cnts, _h = cv2.findContours(blk, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    hull = cv2.contourArea(cv2.convexHull(max(cnts, key=cv2.contourArea))) if cnts else 0
    if hull <= 0 or area / hull < 0.80:
        return None                                  # ragged shape - not a clean picture of the field
    d_now = shop_dist(scr, pup)
    if LAYOUT.get("locked") and LAYOUT.get("lock_area") and LAYOUT.get("acc") is not None:
        # Does the kept outline still belong to THIS farm? After a change of farm (or a field that
        # was rebuilt) the bare field in front of us has another shape: then forget the old outline.
        a0 = LAYOUT["anchor"]
        z = (d_now / LAYOUT["d0"]) if (d_now and LAYOUT.get("d0")) else 1.0
        if True:
            iou = 0.0                                # zoom far off = the shop stands elsewhere = another farm
            if 0.7 < z < 1.4:
                M = np.float32([[1 / z, 0, a0[0] - pup[0] / z], [0, 1 / z, a0[1] - pup[1] / z]])
                cur = cv2.warpAffine(blk, M, (blk.shape[1], blk.shape[0]))
                both = float((cur | LAYOUT["acc"]).sum())
                iou = float((cur & LAYOUT["acc"]).sum()) / both if both else 0.0
                # plots were added to the field: bare soil well outside the kept outline. The kept
                # outline may only be completed by half a plot, so a bigger field needs a new one.
                kd0 = max(9, int(61 * scr.s)) | 1
                ref = LAYOUT.get("acc0") if LAYOUT.get("acc0") is not None else LAYOUT["acc"]
                extra = float((cur & (1 - cv2.dilate(ref, np.ones((kd0, kd0), np.uint8)))).sum())
                if iou >= 0.65 and extra > 450 * scr.s * scr.s:
                    iou = 0.6
            if iou < 0.65:
                LAYOUT["misfit"] = LAYOUT.get("misfit", 0) + 1
                if (0 < iou < 0.50) or LAYOUT["misfit"] >= 2:
                    log("kept field outline does not fit this farm (only %d%% the same) - taking a new one" % (iou * 100))
                    for k in ("locked", "acc", "acc0", "lock_area", "lock_area0", "path", "sig", "votes", "good"):
                        LAYOUT.pop(k, None)
                    LAYOUT["misfit"] = 0
                    state.pop("lock", None)
            else:
                LAYOUT["misfit"] = 0
    if LAYOUT.get("locked") and LAYOUT.get("lock_area") and LAYOUT.get("acc") is not None:
        # An outline is already kept. Fog drifting over the farm hides parts of the field in some
        # pictures, so every bare-soil picture is ADDED to the kept outline: what one picture
        # misses, another one shows. The outline only ever gets more complete.
        a0 = LAYOUT["anchor"]
        z = (d_now / LAYOUT["d0"]) if (d_now and LAYOUT.get("d0")) else 1.0
        if not (0.7 < z < 1.4):
            return None
        M = np.float32([[1 / z, 0, a0[0] - pup[0] / z], [0, 1 / z, a0[1] - pup[1] / z]])
        cur = cv2.warpAffine(blk, M, (blk.shape[1], blk.shape[0]))
        if (cur & LAYOUT["acc"]).sum() < 0.5 * cur.sum():
            return None                              # does not lie on the kept field - ignore this picture
        # only complete the kept outline (holes, edges up to ~1/2 plot) - never let it grow away from the field
        if LAYOUT.get("acc0") is None:
            LAYOUT["acc0"] = LAYOUT["acc"].copy()
        kd = max(9, int(61 * scr.s)) | 1
        cur &= cv2.dilate(LAYOUT["acc0"], np.ones((kd, kd), np.uint8))   # hard limit: 1/2 plot around the first outline
        uni = cv2.morphologyEx(LAYOUT["acc"] | cur, cv2.MORPH_CLOSE, np.ones((kk, kk), np.uint8))
        uni = solid_part(uni, scr)
        cu, _h = cv2.findContours(uni, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        hu = cv2.contourArea(cv2.convexHull(max(cu, key=cv2.contourArea))) if cu else 0
        if hu <= 0 or float(uni.sum()) / hu < 0.80:
            return None
        ua = float(uni.sum())
        if ua < 1.03 * LAYOUT["lock_area"]:
            return None                              # nothing new
        if ua > 1.6 * LAYOUT.get("lock_area0", LAYOUT["lock_area"]) * 1.6:
            problem("field outline looks wrong", "area %d vs %d kept - not used" % (ua, LAYOUT["lock_area"]), scr)
            return None
        LAYOUT.update({"acc": uni, "lock_area": ua, "path": None, "sig": None})
        try:
            cv2.imwrite(LOCK_FILE, uni * 255)
            state["lock"].update({"area": ua})
            save_state()
        except Exception:
            pass
        path = sweep(scr)
        log("field outline completed with this picture - now %d plots" % LAYOUT.get("plots", 0))
        if path:
            draw_path(scr, path, "grid_latest.jpg")
        return path
    if d_now is None:
        return None                                  # shop not visible: zoom unknown, try next time
    LAYOUT["acc0"] = blk.copy()
    LAYOUT.update({"acc": blk, "anchor": pup, "locked": True, "sig": None, "odd": 0, "d0": d_now,
                   "lock_area": area, "lock_area0": area, "path": None})
    if not learn_layout(scr, blk, pup):
        return None
    try:
        cv2.imwrite(LOCK_FILE, blk * 255)
        cv2.imwrite(os.path.join(DBG_DIR, "bare_field.png"), scr.img)
        state["lock"] = {"anchor": [int(pup[0]), int(pup[1])], "d0": d_now, "area": area, "w": scr.w, "h": scr.h, "v": 4}
        save_state()
    except Exception:
        pass
    log("field is bare soil - exact field outline taken and saved (%d plots)" % LAYOUT.get("plots", 0))
    path = [(int(x), int(y)) for x, y in LAYOUT["path"]]
    draw_path(scr, path, "grid_latest.jpg")
    return path


def align_path(scr, path, fm):
    """Fine-tune the sweep on the picture of this very moment: slide it a few pixels until it
    lies exactly on the field. Without this a small error in the puppet position moved the whole
    sweep off the field (front rows missed, the far end running out towards the truck)."""
    h, w = fm.shape
    pts = np.array(path, np.int32)
    best, best_sc = (0, 0), -1e9
    rng = range(-40, 41, 5)
    for sy in rng:
        ys = pts[:, 1] + sy
        for sx in rng:
            xs = pts[:, 0] + sx
            ok = (xs >= 0) & (xs < w) & (ys >= 0) & (ys < h)
            sc = float(fm[ys[ok], xs[ok]].sum()) - 0.02 * (abs(sx) + abs(sy))
            if sc > best_sc:
                best_sc, best = sc, (sx, sy)
    on0 = float(fm[np.clip(pts[:, 1], 0, h - 1), np.clip(pts[:, 0], 0, w - 1)].mean())
    on1 = (best_sc + 0.02 * (abs(best[0]) + abs(best[1]))) / float(len(pts))
    LAYOUT["on_field"] = on1
    if best != (0, 0) and on1 > on0 + 0.02:
        if abs(best[0]) + abs(best[1]) >= 15 and time.time() - LAYOUT.get("shift_logged", 0) > 60:
            LAYOUT["shift_logged"] = time.time()
            log("sweep moved onto the field by (%+d, %+d) px - %d%% -> %d%% on field" % (
                best[0], best[1], on0 * 100, on1 * 100))
        return [(int(x + best[0]), int(y + best[1])) for x, y in path]
    return path


def near(mask, pt, r):
    x, y = int(pt[0]), int(pt[1])
    r = int(r)
    h, w = mask.shape
    return mask[max(0, y - r):min(h, y + r), max(0, x - r):min(w, x + r)].mean() if 0 <= x < w and 0 <= y < h else 0


def first_field_ripe(scr, path):
    """Is the first plot (next to the puppet) ready to cut?"""
    rm = scr.ripe_mask()
    first = path[:12]
    return sum(1 for p in first if near(rm, p, int(7 * scr.s)) > 0.4) >= 0.3 * len(first)


def wait_settle(max_s=3.5, why="stars"):
    """After cutting, XP stars and wheat icons fly across the field. Wait until they are gone
    and the picture stops changing, so taps hit the field and not an animation."""
    t0 = time.time()
    prev = None
    calm = 0
    while time.time() - t0 < max_s:
        s = shot()
        pa = s.play_area()
        b, g, r = [s.img[:, :, i].astype(np.int16) for i in range(3)]
        stars = (((b > 190) & (r < 120) & (g > 90) & (g < 210)) * pa).sum() / float(pa.sum() + 1)
        flying = (((r > 225) & (g > 190) & (b < 80)) * pa).sum() / float(pa.sum() + 1)
        # compare only the field area (snow, animals and people move elsewhere all the time)
        fa = cv2.dilate(s.farm(), np.ones((9, 9), np.uint8)) > 0
        gray = cv2.cvtColor(s.img, cv2.COLOR_BGR2GRAY).astype(np.float32)
        diff = 255.0 if prev is None else float(np.abs(gray - prev)[fa].mean()) if fa.any() else 0.0
        prev = gray
        if stars < 0.004 and flying < 0.02 and diff < 6:
            calm += 1
            if calm >= 2:
                if time.time() - t0 > 1.0:
                    log("screen settled after %.1fs (%s gone)" % (time.time() - t0, why))
                return s
        else:
            calm = 0
        sleep(0.35)
    log("screen still busy after %.0fs - continuing" % max_s)
    return shot()


def leftover_pass(kind):
    """Plots the big sweep missed (ripe left after cutting / empty left after sowing):
    sweep tightly over just those, up to two times."""
    for attempt in range(2):
        s = wait_settle(why="XP stars") if kind == "harvest" else wait_settle(2.5, "seed animation")
        if s.find("silo_full", 0.70):
            return
        close_popups(s)
        s = shot()
        if kind == "harvest":
            m = s.ripe_mask()
        else:
            m = s.soil_mask().copy()
            m[cv2.dilate(s.ripe_mask() | growing_mask(s), np.ones((7, 7), np.uint8)) > 0] = 0
        blobs = [b for b in s.blobs(m, 120) if fill_ratio(b) > 0.2]
        if not blobs:
            if attempt:
                log("%s leftovers done" % kind)
            return
        pts = zigzag([b[2] for b in blobs], s, step=9)
        if len(pts) < 3:
            return
        log("%s: %d plots missed - going over them again" % (kind, len(blobs)))
        tap = pts[0]
        if not safe_touch(tap[0], tap[1], s, "%s leftover" % kind):
            return
        sleep(0.4)
        s2 = shot()
        if kind == "harvest":
            tool = s2.find("sickle", 0.70) or s2.find("sickle2", 0.70)
            if not tool:
                close_popups(s2)
                return
            x1, y1, x2, y2 = tool[3]
            start = (x1 + (x2 - x1) * 0.30, y1 + (y2 - y1) * 0.30)
        else:
            tool = None
            for h in s2.find_all("seed_wheat", 0.60):
                corn = s2.find("seed_corn", 0.60, region=h[3])
                if not (corn and corn[2] >= h[2]):
                    tool = h
                    break
            if not tool:
                close_popups(s2)
                return
            start = (tool[0], tool[1])
        drag_path([start] + compress(pts))


def harvest_all(scr):
    path = sweep(scr)
    if not path:
        return harvest(scr)                      # fallback: old way
    rm = scr.ripe_mask()
    ripe_pts = [p for p in path if near(rm, p, int(6 * scr.s)) > 0.4]
    pup = puppet_pos(scr)
    if pup:                                       # cut starting from the ripe plot nearest the puppet
        ripe_pts.sort(key=lambda p: (p[0] - pup[0]) ** 2 + (p[1] - pup[1]) ** 2)
    tap = ripe_pts[0] if ripe_pts else None
    if tap is None:
        return 0
    if not safe_touch(tap[0], tap[1], scr, "ripe field"):
        return 0
    sleep(0.35)
    s2 = shot()
    sk = s2.find("sickle", 0.70) or s2.find("sickle2", 0.70)
    if not sk:
        failed()
        log("no sickle appeared")
        close_popups(s2)
        return 0
    x1, y1, x2, y2 = sk[3]
    grab = (x1 + (x2 - x1) * 0.30, y1 + (y2 - y1) * 0.30)
    t0 = time.time()
    drag_path([grab] + compress(path))
    log("harvest sweep over whole field grid (%d pts, %.1fs)" % (len(path), time.time() - t0))
    progress()
    leftover_pass("harvest")
    state["wheat"] = min(150, state.get("wheat", 0) + len(path) // 3)
    save_state()
    sleep(0.5)
    s3 = shot()
    if s3.find("silo_full", 0.70):
        close_popups(s3)
        return -1
    return 1


def plant_all(scr):
    scr = wait_settle(why="XP stars")            # let the harvest animation finish before tapping
    path = sweep(scr)
    if not path:
        return plant(scr)
    sm = scr.soil_mask()
    busy = scr.ripe_mask() | growing_mask(scr)
    cand = [p for p in path if near(sm, p, int(6 * scr.s)) > 0.35 and near(busy, p, int(6 * scr.s)) < 0.1]
    if not cand:
        return 0
    pup = puppet_pos(scr)
    if pup:                                       # start at the empty plot nearest the puppet
        cand.sort(key=lambda p: (p[0] - pup[0]) ** 2 + (p[1] - pup[1]) ** 2)
        log("empty plot nearest the puppet at %s" % (cand[0],))
    seed = None
    tried = 0
    for c in cand[:40:8]:                        # nearest empty plot first, then a few further away
        if not safe_touch(c[0], c[1], scr, "empty field"):
            return 0
        sleep(0.4)
        s2 = shot()
        nearr = 260 * s2.s
        for h in s2.find_all("seed_wheat", 0.60):
            if abs(h[0] - c[0]) < nearr and abs(h[1] - c[1]) < nearr:
                corn = s2.find("seed_corn", 0.60, region=h[3])
                if corn and corn[2] >= h[2]:
                    continue
                seed = h
                break
        if seed:
            break
        tried += 1
        dbg(s2, "plant_noseed")
        close_popups(s2)
        scr = shot()
        if tried >= 3:
            break
    if not seed:
        failed()
        log("seed menu did not open")
        return 0
    for x1, y1, x2, y2, n in s2.danger_boxes():
        if x1 <= seed[0] <= x2 and y1 <= seed[1] <= y2:
            log("wheat seed overlaps", n, "- skip")
            return 0
    t0 = time.time()
    drag_path([(seed[0], seed[1])] + compress(path))
    log("planting sweep over whole field grid (%d pts, %.1fs)" % (len(path), time.time() - t0))
    progress()
    leftover_pass("plant")
    sleep(0.4)
    return 1


# ----------------------------------------------------------------- v4.1: one probe plot next to the puppet
PROBE_EVERY = 10      # seconds between checks of the probe plot while waiting


def leftovers(scr, path, want):
    """Plots the sweep did not reach (also ones outside the stored field outline, right next to it).
    Returns a list of blobs, each a serpentine list of points covering that blob."""
    try:
        if want == "ripe":
            m = (scr.ripe_mask() > 0).astype(np.uint8)
        else:
            busy = scr.ripe_mask() | growing_mask(scr)
            m = ((bare_soil_mask(scr) > 0) & ~(busy > 0)).astype(np.uint8)
        pts = np.array([[int(x), int(y)] for x, y in path], np.int32)
        zone = np.zeros(m.shape, np.uint8)
        cv2.fillConvexPoly(zone, cv2.convexHull(pts), 1)
        k = int(70 * scr.s) | 1
        zone = cv2.dilate(zone, np.ones((k, k), np.uint8))          # the field and ~1.5 plots around it
        m &= zone
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        n, lab, st, cen = cv2.connectedComponentsWithStats(m, 8)
        out = []
        step_y = max(8, int(12 * scr.s))
        for i in range(1, n):
            if st[i, cv2.CC_STAT_AREA] < 180 * scr.s * scr.s:
                continue
            ys, xs = np.where(lab == i)
            rows = []
            for j, y in enumerate(range(int(ys.min()) + 3, int(ys.max()), step_y)):
                xx = xs[ys == y]
                if len(xx) == 0:
                    continue
                a, b = (int(xx.min()) + 4, y), (int(xx.max()) - 4, y)
                rows += [a, b] if j % 2 == 0 else [b, a]
            if not rows:
                rows = [(int(cen[i][0]), int(cen[i][1]))]
            out.append(rows)
        out.sort(key=lambda r: r[0][0])
        return out
    except Exception:
        return []


PROBE_ALT = {"n": 0}
GROW = {"at": 0.0, "seen": False}      # when the wheat will be ripe (read from the timer bar)
WHEAT_SECONDS = 120                    # growing time of wheat


def grow_timer(scr):
    """Seconds until the tapped crop is ripe, read from the blue progress bar of the timer popup
    (light blue = time gone, dark blue = time left). None when no timer bar is on the screen.
    Only the bar is LOOKED at - the lightning / diamond button next to it is never touched."""
    k = scr.s
    x1, x2, y1, y2 = int(385 * k), int(700 * k), int(398 * k), int(448 * k)
    reg = scr.img[y1:y2, x1:x2].astype(int)
    b, g, r = reg[:, :, 0], reg[:, :, 1], reg[:, :, 2]
    light = (b > 225) & (g > 150) & (g < 215) & (r > 30) & (r < 110)
    dark = (b > 130) & (b < 190) & (g > 55) & (g < 105) & (r < 45)
    best = None
    for row in range(reg.shape[0]):
        nl, nd = int(light[row].sum()), int(dark[row].sum())
        if nl + nd >= 200 * k and (best is None or nl + nd > best[0]):
            best = (nl + nd, nd)
    if not best:
        return None
    left = best[1] / float(best[0]) * WHEAT_SECONDS + 2.5
    return max(0.0, min(WHEAT_SECONDS + 5.0, left))



PROBE_FRONT_ONLY = True   # the bot taps ONE plot only: the one in front of the puppet. Never a plot elsewhere.


def probe_point(scr, path, want=None):
    """The field point nearest the puppet - the ONLY place the bot taps on the fields.
    want='ripe' / 'empty' (used to finish plots that were missed): with PROBE_FRONT_ONLY the same
    front plot, and only if it is in that state - else None (the missed plots wait for the next
    round; the bot does not go tapping around the field)."""
    if want and PROBE_FRONT_ONLY:
        q = probe_point(scr, path)
        if not q:
            return None
        r8 = int(8 * scr.s)
        if want == "ripe":
            return q if near(scr.ripe_mask(), q, r8) > 0.5 else None
        busy = scr.ripe_mask() | growing_mask(scr)
        return q if (near(scr.soil_mask(), q, r8) > 0.45 and near(busy, q, r8) < 0.05) else None
    pup = puppet_pos(scr) or LAYOUT.get("anchor")     # puppet hidden by a menu: its last known place
    if not pup or not path:
        return None
    fm = ((field_mask(scr) > 0) | (bare_soil_mask(scr) > 0) | (scr.ripe_mask() > 0)).astype(np.uint8)
    pts = [p for p in path if near(fm, p, int(5 * scr.s)) > 0.6]
    if not pts:                                        # nothing clearly on the field: the best-covered points
        sc = sorted(path, key=lambda p: -near(fm, p, int(7 * scr.s)))
        pts = sc[:max(1, len(sc) // 10)]
    if want == "ripe":
        rm = scr.ripe_mask()
        pts = [p for p in pts if near(rm, p, int(8 * scr.s)) > 0.6]
        # ripe wheat stands taller than its plot and hangs over the plot behind it: a tap in the
        # upper part of the yellow lands on that other plot. Tap where the yellow reaches well
        # above the point - that is the ground of the ripe plot itself.
        low = [p for p in pts if near(rm, (p[0], p[1] - 14 * scr.s), int(4 * scr.s)) > 0.6]
        pts = low or pts
    elif want == "empty":
        sm = scr.soil_mask()
        busy = scr.ripe_mask() | growing_mask(scr)
        pts = [p for p in pts if near(sm, p, int(8 * scr.s)) > 0.45 and near(busy, p, int(8 * scr.s)) < 0.05]
    if not pts and want:
        # the missed plot is not on the sweep at all (outside the stored outline): tap it directly
        pts = [(sum(q[0] for q in b) // len(b), sum(q[1] for q in b) // len(b)) for b in leftovers(scr, path, want)]
    if not pts:
        return None
    # Always the plot in front of the puppet. The nearest sweep point lies on the rim of the field,
    # where a tap sometimes opens nothing - so the tap goes a few pixels inwards (towards the middle
    # of the field), and one step further in after every miss. Never more than about one plot deep.
    p0 = min(pts, key=lambda p: (p[0] - pup[0]) ** 2 + (p[1] - pup[1]) ** 2)
    if want is not None:
        return p0
    # "inwards" = into the field AS SEEN in this picture (not along the stored sweep: a sweep that
    # also runs over a bit of road pulled the tap onto the road, and then no menu ever opened).
    # Of all points close to p0 take the one lying deepest inside the field - about the middle of
    # the first plot; one step further in after every miss.
    reach = int((20 + 12 * min(3, int(PROBE_ALT.get("n", 0)))) * scr.s)
    dt = cv2.distanceTransform(fm, cv2.DIST_L2, 3)
    x0, y0 = int(p0[0]), int(p0[1])
    x1, y1 = max(0, x0 - reach), max(0, y0 - reach)
    win = dt[y1:min(scr.h, y0 + reach + 1), x1:min(scr.w, x0 + reach + 1)].copy()
    yy, xx = np.mgrid[0:win.shape[0], 0:win.shape[1]]
    win[(xx + x1 - x0) ** 2 + (yy + y1 - y0) ** 2 > reach * reach] = 0
    if win.size and win.max() >= 4 * scr.s:
        iy, ix = np.unravel_index(int(np.argmax(win)), win.shape)
        return (float(x1 + ix), float(y1 + iy))
    return p0


def find_seed(s2, c):
    near_px = 260 * s2.s
    for h in s2.find_all("seed_wheat", 0.60):
        if abs(h[0] - c[0]) < near_px and abs(h[1] - c[1]) < near_px:
            corn = s2.find("seed_corn", 0.60, region=h[3])
            if corn and corn[2] >= h[2]:
                continue
            for x1, y1, x2, y2, n in s2.danger_boxes():
                if x1 <= h[0] <= x2 and y1 <= h[1] <= y2:
                    break
            else:
                return h
    return None


def probe(scr, path, want=None):
    """Tap the probe plot once and see what the game offers: 'sickle', 'seed', 'growing' or None.
    Both the tool AND the field itself must agree, so a timer bubble is never mistaken for a tool."""
    if want is None:
        # A sickle menu is already open (left from an earlier tap; it also hides the puppet).
        # The game only shows it on ripe wheat, so use it straight away - never sit and look at it.
        for name in ("sickle2", "sickle"):
            h = scr.find(name, 0.80)
            if h:
                log("sickle menu is already open - using it")
                x1, y1, x2, y2 = h[3]
                return "sickle", (x1 + (x2 - x1) * 0.30, y1 + (y2 - y1) * 0.30), path[0]
    p0 = probe_point(scr, path, want)
    if not p0:
        return None, None, None
    r = int(12 * scr.s)
    ripe_m = scr.ripe_mask()
    ripe_here = near(ripe_m, p0, r)
    pts = path[::max(1, len(path) // 40)]
    grid_ripe = sum(1 for p in pts if near(ripe_m, p, r) > 0.30) / float(max(1, len(pts)))
    if want is None:
        ripe_here = max(ripe_here, grid_ripe)       # the probe plot can be hidden under an open tool menu
    else:
        grid_ripe = 0
    # a sickle menu left open from the last tap: use it straight away instead of tapping again
    if grid_ripe > 0.30:
        for name in ("sickle2", "sickle"):
            h = scr.find(name, 0.80)
            if h:
                log("sickle menu already open and the fields are ripe - using it")
                x1, y1, x2, y2 = h[3]
                return "sickle", (x1 + (x2 - x1) * 0.30, y1 + (y2 - y1) * 0.30), p0
    busy = scr.ripe_mask() | growing_mask(scr)
    empty_here = near(scr.soil_mask(), p0, r) > 0.30 and near(busy, p0, r) < 0.15
    if not safe_touch(p0[0], p0[1], scr, "probe plot next to the puppet"):
        return None, None, p0
    # the tool menu pops in with a short zoom animation: look a few times instead of once
    reach = 230 * scr.s
    sk = None
    sk_thr = 0.72 if ripe_here > 0.25 else 0.80   # field is clearly ripe -> accept a slightly weaker match
    s2 = None
    for attempt in range(4):
        sleep(0.35)
        s2 = shot()
        for name in ("sickle2", "sickle"):
            for h in s2.find_all(name, sk_thr):
                if abs(h[0] - p0[0]) < reach and abs(h[1] - p0[1]) < reach:
                    sk = h
                    break
            if sk:
                break
        if sk or seed_menu_open(s2):
            break
    if not sk and s2.find("seed_corn", 0.70) and not seed_menu_open(s2):
        sleep(0.3)                                  # menu still sliding open - look once more
        s2 = shot()
    if sk and (ripe_here > 0.25 or sk[2] >= 0.80):
        # the game only offers the sickle on ripe wheat, so a clear sickle is enough
        # (a field that is half ripe / half growing used to be refused here and the sickle stayed open)
        x1, y1, x2, y2 = sk[3]
        return "sickle", (x1 + (x2 - x1) * 0.30, y1 + (y2 - y1) * 0.30), p0
    seed = None
    for h in s2.find_all("seed_wheat", 0.66):
        if abs(h[0] - p0[0]) < reach and abs(h[1] - p0[1]) < reach:
            seed = h
            break
    menu = seed is not None and (seed_badge(s2, seed) or s2.find("seed_corn", 0.70) is not None)   # its count label (or corn) = the real seed menu
    # The seed menu with its count label only ever opens on an EMPTY plot - so it is trusted even
    # when ripe wheat stands right next to that plot (a half-cut field used to be refused here:
    # the menu was open, the bot said "field says ripe", sowed nothing and stood still).
    if seed and menu and (ripe_here < 0.25 or seed_badge(s2, seed)):
        danger = any(x1 <= seed[0] <= x2 and y1 <= seed[1] <= y2 for x1, y1, x2, y2, n in s2.danger_boxes())
        if not danger:
            n_seed = seed_count(s2, seed)            # the real stock, written on the seed's own label
            if n_seed is not None and n_seed != state.get("wheat"):
                state["wheat"] = n_seed
                save_state()
            return "seed", (seed[0], seed[1]), p0
    if empty_here and not (sk or seed):
        dbg(s2, "probe_empty_no_menu")
        problem("seed menu not recognised")
    if sk or seed:
        dbg(s2, "probe_rejected")
        log("probe: tool-like picture but field says %s - not dragging" % (
            "ripe" if ripe_here > 0.25 else "empty" if empty_here else "growing"))
    t_left = grow_timer(s2)
    GROW["seen"] = t_left is not None
    if t_left is not None:
        GROW["at"] = time.time() + t_left + 3.0     # +3 s: the plots sown last ripen a moment later
        GROW["left"] = t_left
    return "growing", None, p0                      # timer bubble: never touch it (speed-up costs diamonds)


def after_menu(scr, path):
    """The tool menu is open now. Move the sweep (planned on `scr`, before the tap) by the camera
    movement the menu caused, so it lies on the field as it is on screen at this moment."""
    if LAYOUT.pop("pre_shifted", False):
        return path                                  # already placed for the current picture
    now = shot()
    # The camera does not jump, it SLIDES for a moment after the menu appears. Measured too early
    # the sweep is moved by only part of the way and a whole row of plots is left standing
    # (seen on a farm whose field lies near the screen edge). So wait until two pictures in a
    # row show no more movement, then measure.
    for _ in range(6):
        sleep(0.12)
        nxt = shot()
        m2 = cam_move(now.img, nxt.img)
        now = nxt
        if m2 is not None and move_size(m2, scr.w, scr.h) < 2:
            break
    M = cam_move(scr.img, now.img)
    if M is None:
        problem("camera movement unknown", "after opening the tool menu", now)
        return path
    d = move_size(M, scr.w, scr.h)
    if d >= 3:
        log("camera moved up to %d px (zoom x%.2f) when the menu opened - sweep moved with it" % (
            d, float(np.hypot(M[0, 0], M[1, 0]))))
        return move_path(path, M)
    return path


def ripe_replan(path, p0):
    """The sickle is out: look at the field once more and plan the cut again if it shows more.
    The bot arrives the second the FIRST plot turns ripe. The plots sown a few seconds later are
    then still in their last growing step, which shows as neither 'growing' nor 'ripe' - so the
    sweep planned before the tap covered only part of the field and whole groups of plots were
    left standing. A moment later, with the sickle in hand, all of it is golden and one block."""
    try:
        s = shot()
        keep = {k: LAYOUT.get(k) for k in ("path", "plots", "sig", "t")}
        ok = learn_layout(s, field_mask(s), p0)
        new = [(int(x), int(y)) for x, y in (LAYOUT.get("path") or [])]
        n_new = LAYOUT.get("plots", 0)
        LAYOUT.update(keep)
        if not ok or len(new) < 4:
            return path
        th = max(8, int(26 * s.s))
        a = np.zeros((s.h, s.w), np.uint8)
        b = np.zeros((s.h, s.w), np.uint8)
        cv2.polylines(a, [np.array([[int(x), int(y)] for x, y in path], np.int32)], False, 1, th)
        cv2.polylines(b, [np.array(new, np.int32)], False, 1, th)
        cov = float((a & b).sum()) / max(1.0, float(b.sum()))
        if cov >= 0.93:
            return path
        log("field shows fuller with the sickle out (the first sweep covered %d%% of it) - cut planned again" % (cov * 100))
        if n_new > (LAYOUT.get("plots") or 0):
            LAYOUT["plots"] = n_new
        return [(int(p0[0]), int(p0[1]))] + new
    except Exception:
        return path


def double_sweep(start, path):
    """Out and back over the whole grid in one drag, so plots missed on the way out get it on the way back."""
    c = compress(path)
    drag_path([start] + c + c[::-1][1:])


def spot_sweep(start, scr, path, want, whole=False):
    """Finish missed plots: drag the tool straight over every leftover blob seen in `scr`
    (there and back), optionally after one more pass over the whole grid."""
    blobs = leftovers(scr, path, want)
    pts = []
    if whole or not blobs:
        pts += compress(path)
    for b in blobs:
        pts += b + b[::-1]
    log("going over %d missed spot(s)%s" % (len(blobs), " + whole grid" if (whole or not blobs) else ""))
    pts = after_menu(scr, pts)
    drag_path([start] + pts)


# ----------------------------------------------------------------- sell
SALE_FIRST_ITEM = (0.260, 0.273)
SALE_PRICE_MIN = (0.669, 0.530)
SALE_PUT = (0.710, 0.930)
CRATES = [(x, y) for y in (0.379, 0.659) for x in (0.198, 0.345, 0.493, 0.641, 0.788)]


# ----------------------------------------------------------------- bakery (bread from spare wheat)
BREAD_WHEAT = 2            # wheat for one loaf
BREAD_SECONDS = 300        # baking time of one loaf


def bakery_pos(scr):
    return scr.find("bakery", 0.70)


def bread_waiting(scr, b):
    """A finished loaf lies on the board in front of the oven."""
    k = scr.s
    reg = (b[0] - 45 * k, b[1] + 18 * k, b[0] + 65 * k, b[1] + 80 * k)
    return scr.find("bread_ready", 0.78, region=reg)


def empty_slots(s):
    """Free oven slots (the two slots are drawn at different angles -> two pictures)."""
    out = []
    for n in ("slot_empty", "slot_empty2"):
        for h in s.find_all(n, 0.76):
            if all(abs(h[0] - o[0]) > 40 * s.s for o in out):
                out.append(h)
    return out


def oven_in_menu(s, b):
    """Where the oven stands while its menu is open. The camera may slide when the menu opens,
    so the place seen before the tap is not trusted: the menu title fixes it."""
    t = s.find("bakery_title", 0.72)
    if not t:
        return b
    ex, ey = t[0] - 193 * s.s, t[1] + 118 * s.s
    for h in s.find_all("bakery", 0.66):
        if abs(h[0] - ex) < 70 * s.s and abs(h[1] - ey) < 70 * s.s:
            return h
    return (ex, ey)


def spare_loaves():
    """How many loaves the wheat above the keep-limit pays for."""
    if SEED_FIRST["on"]:
        return 0
    return max(0, int((state.get("wheat", 0) - reserve()) // BREAD_WHEAT))


def bakery_due(scr=None):
    return MAKE_BREAD and time.time() >= state.get("bake_next", 0)


def close_bakery(b):
    """The oven menu has no X: it closes with a tap on free grass. Only grass is tapped."""
    for dx, dy in ((120, -200), (150, -170), (60, -215)):
        s = shot()
        if not s.find("bakery_title", 0.72):
            return True
        x = min(max(b[0] + dx * s.s, 60 * s.s), s.w - 120 * s.s)
        y = min(max(b[1] + dy * s.s, 110 * s.s), s.h - 110 * s.s)
        pt = s.img[int(y) - 5:int(y) + 6, int(x) - 5:int(x) + 6].reshape(-1, 3).astype(int)
        grass = (pt[:, 1] > 120) & (pt[:, 1] > pt[:, 2] + 25) & (pt[:, 1] > pt[:, 0] + 40)
        if grass.mean() < 0.95:                                    # not plain grass -> try the next spot
            continue
        safe_touch(x, y, s, "close oven menu (grass)")
        sleep(0.7)
    s = shot()
    if s.find("bakery_title", 0.72):
        problem("oven menu did not close", "", s)
        close_popups(s)
        return False
    return True


def bakery_cycle(scr):
    """Collect finished bread, then fill the empty oven slots with bread while spare wheat lasts.
    Touches only: the oven, the bread picture (dragged onto the oven) and grass. Never the
    '+ diamonds' slot or the speed-up button."""
    if not MAKE_BREAD:
        return False
    b = bakery_pos(scr)
    if not b:
        state["bake_next"] = time.time() + 30
        return False
    did = False
    s = scr
    for _ in range(4):                               # 1) collect what is ready (one tap = one loaf)
        if not bread_waiting(s, b):
            break
        safe_touch(b[0], b[1], s, "collect bread")
        sleep(1.2)
        s = shot()
        if s.find("bakery_title", 0.72):             # the menu opened instead - nothing was lying there
            break
        if not bread_waiting(s, b):
            state["bread_stock"] = state.get("bread_stock", 0) + 1
            log("bread collected (ready to sell: %d)" % state["bread_stock"])
            step("bread_collect")
            progress()
            did = True
        b = bakery_pos(s) or b
    want = min(2, spare_loaves())
    if want <= 0:
        state["bake_next"] = time.time() + (40 if did else 60)
        save_state()
        if s.find("bakery_title", 0.72):
            close_bakery(b)
        return did
    if not s.find("bakery_title", 0.72):             # 2) open the oven menu
        for _ in range(2):
            safe_touch(b[0], b[1], s, "open oven")
            sleep(1.1)
            s = shot()
            if s.find("bakery_title", 0.72):
                break
            if s.find("close_x", 0.78) or s.find("silo_full", 0.70):
                close_popups(s)
                s = shot()
    if not s.find("bakery_title", 0.72):
        problem("oven menu did not open", "", s)
        state["bake_next"] = time.time() + 90
        save_state()
        return did
    dbg(s, "b1_oven")
    b = oven_in_menu(s, b)
    made = 0
    for _ in range(want):                            # 3) one drag per loaf
        empty = empty_slots(s)
        icon = s.find("bread_icon", 0.72)
        if not empty or not icon:
            break
        if not hayday_in_front():
            break
        # press the bread picture, hold a moment so the game picks it up, carry it onto the oven
        TOUCH.path([(int(icon[0]), int(icon[1])), (int(b[0]), int(b[1] + 4 * s.s))], speed=320.0, hold=0.25)
        sleep(1.1)
        s = shot()
        if not s.find("bakery_title", 0.72):         # a window came up (e.g. not enough wheat): close it, stop
            problem("oven - unexpected screen after the drag", "", s)
            close_popups(s)
            state["wheat"] = min(state.get("wheat", 0), reserve())
            break
        if len(empty_slots(s)) >= len(empty):
            problem("oven - bread was not queued", "", s)
            break
        made += 1
        state["wheat"] = max(0, state.get("wheat", 0) - BREAD_WHEAT)
    dbg(s, "b2_queued")
    if made:
        log("bakery: %d bread in the oven (wheat left ~%d)" % (made, state.get("wheat", 0)))
        step("bake", loaves=made)
        progress()
        state["bake_next"] = time.time() + 60        # a loaf queued earlier may get ready sooner
    else:
        state["bake_next"] = time.time() + 120       # both slots busy (or nothing possible): look again later
    save_state()
    close_bakery(b)
    return did or made > 0


BARN_TAB = (125 / 960.0, 262 / 540.0)
SILO_TAB = (122 / 960.0, 165 / 540.0)
PRICE_MAX = (724 / 960.0, 288 / 540.0)


def sale_tab(s, which):
    t = s.find("barn_tab", 0.72)
    if t:
        return (t[0], t[1]) if which == "barn" else (t[0] - 3 * s.s, t[1] - 97 * s.s)
    return s.P(*(BARN_TAB if which == "barn" else SILO_TAB))


def sale_view(s):
    """Which list the New Sale window shows: 'silo', 'barn' or None (window not open).
    The two titles differ only in their first word ("Silo Storage" / "Barn Storage"), and the shared
    "Storage:" alone once made a barn title pass for the silo. So after the title is found, only
    its first word is compared, on the full-size picture."""
    ha = s.find_all("sale_title", 0.50)
    hb = s.find_all("barn_title", 0.50)
    a = ha[0][2] if ha else 0.0
    b = hb[0][2] if hb else 0.0
    if max(a, b) < 0.70:
        return None
    top = ha[0] if a >= b else hb[0]
    k = s.s
    x1, y1 = int(max(0, top[3][0] - 14 * k)), int(max(0, top[3][1] - 10 * k))
    x2, y2 = int(top[3][0] + 75 * k), int(top[3][3] + 10 * k)
    reg = s.img[y1:y2, x1:x2]
    silo_w = tpl("sale_title", k)
    silo_w = silo_w[:, :int(silo_w.shape[1] * 0.335)]          # just the word "Silo"
    barn_w = tpl("barn_title", k)
    sc = []
    for t in (silo_w, barn_w):
        if reg.shape[0] < t.shape[0] or reg.shape[1] < t.shape[1]:
            sc.append(0.0)
        else:
            sc.append(float(cv2.matchTemplate(reg, t, cv2.TM_CCOEFF_NORMED).max()))
    if max(sc) >= 0.55 and abs(sc[0] - sc[1]) >= 0.05:
        view = "silo" if sc[0] > sc[1] else "barn"
    else:
        view = "silo" if a > b else "barn"
    if abs(a - b) >= 0.08 and (view == "silo") == (a > b):     # only when the title is read without doubt
        note_capacity(s, view, ha[0] if view == "silo" else hb[0])
    return view


_cap_seen = {}


def note_capacity(s, view, title):
    """Remember how much the silo / barn can hold: the number behind the slash in the window
    title ("Silo Storage: 90/175"). A visitor asking for more than that can never be served."""
    if time.time() - _cap_seen.get(view, 0) < 120:
        return
    try:
        x1, y1, x2, y2 = [int(v) for v in title[3]]
        k = s.s
        crop = s.img[max(0, y1 - int(6 * k)):y2 + int(6 * k), x2:x2 + int(120 * k)]
        b_, g_, r_ = [crop[:, :, i].astype(np.int16) for i in range(3)]
        wh = ((r_ > 215) & (g_ > 215) & (b_ > 205)).astype(np.uint8)
        n, lab, st, _ = cv2.connectedComponentsWithStats(wh, 4)
        hs = crop.shape[0]
        comps = sorted((int(st[i][0]), int(st[i][2]), int(st[i][3]), int(st[i][4])) for i in range(1, n)
                       if st[i][3] >= hs * 0.3 and st[i][4] >= 12)
        slash = [c for c in comps if c[3] < 0.35 * c[1] * c[2] and c[2] > hs * 0.4]   # thin stroke: fills little of its box
        if len(slash) != 1:
            return
        xa, xb = slash[0][0] + slash[0][1] + 1, comps[-1][0] + comps[-1][1]
        if xb - xa < 4:
            return
        sub = cv2.copyMakeBorder(crop[:, max(0, xa - 3):xb + 3], 3, 3, 3, 3, cv2.BORDER_CONSTANT, value=(60, 90, 140))
        cap = read_number(sub)
        if cap and 50 <= cap <= 999:
            _cap_seen[view] = time.time()
            if state.get(view + "_cap") != cap:
                state[view + "_cap"] = cap
                save_state()
    except Exception:
        pass


def to_silo_tab(s):
    """Bring the New Sale window back to the silo list (the game remembers the barn tab)."""
    if sale_view(s) != "barn":
        return s
    for i in range(6):
        if i in (0, 3):
            x, y = sale_tab(s, "silo")
            safe_touch(x, y, s, "silo tab")
        sleep(0.45)
        s = shot()
        if sale_view(s) == "silo":
            break
    return s


def list_bread(cs, s):
    """One crate of bread (all loaves, up to 10) at the highest price. Returns True when listed."""
    safe_touch(cs[0], cs[1], s, "new sale (bread)")
    sleep(0.7)
    s = shot()
    if sale_view(s) is None:
        problem("new-sale screen not recognised (bread)", "", s)
        close_one(s)
        return False
    if sale_view(s) != "barn":
        for i in range(6):                           # the list slides over: look a few times, tap once more
            if i in (0, 3):
                x, y = sale_tab(s, "barn")
                safe_touch(x, y, s, "barn tab")
            sleep(0.45)
            s = shot()
            if sale_view(s) == "barn":
                break
        if sale_view(s) != "barn":
            problem("barn list did not open", "", s)
            close_one(s)
            return False
    k = s.s
    lst = (185 * k, 95 * k, 535 * k, 520 * k)
    h = None
    for i in range(5):
        h = s.find("barn_bread", 0.80, region=lst)
        if h:
            break
        if not hayday_in_front():
            break
        TOUCH.swipe((int(360 * k), int(430 * k)), (int(360 * k), int(230 * k)), duration=0.6)   # scroll the list
        sleep(0.9)
        s = shot()
    dbg(s, "b3_barn")
    if not h:
        log("no bread in the barn right now")
        state["bread_stock"] = 0
        save_state()
        close_one(to_silo_tab(s))
        return False
    safe_touch(h[0], h[1], s, "pick bread")
    sleep(0.45)
    s = shot()
    if not s.find("sale_bread", 0.76, region=(600 * k, 100 * k, 820 * k, 200 * k)):
        problem("bread was not selected", "", s)
        close_one(to_silo_tab(s))
        return False
    pm = s.find("price_max", 0.74, region=(560 * k, 250 * k, 820 * k, 320 * k))
    x, y = (pm[0], pm[1]) if pm else s.P(*PRICE_MAX)
    safe_touch(x, y, s, "highest price")
    sleep(0.35)
    s = shot()
    dbg(s, "b4_price")
    put = s.find("put_on_sale", 0.72)
    x, y = (put[0], put[1]) if put else s.P(*SALE_PUT)
    safe_touch(x, y, s, "put bread on sale")
    sleep(0.8)
    s = shot()
    if sale_view(s) is not None:
        problem("bread listing failed", "", s)
        close_one(to_silo_tab(s))
        failed()
        return False
    state["bread_stock"] = 0
    save_state()
    progress()
    log("bread put on sale at the highest price")
    step("bread_listed")
    return True


def sell_bread(s):
    """Called inside the open shop. Lists bread when enough loaves were collected and a crate is free."""
    if not MAKE_BREAD:
        return s
    if state.get("bread_stock", BREAD_SELL_MIN) < BREAD_SELL_MIN:
        return s
    if time.time() < state.get("bread_try", 0):
        return s
    if len(s.find_all("crate_bread", 0.80)) >= BREAD_MAX_CRATES:
        return s
    cs = s.find("create_sale", 0.65)
    if not cs:
        return s
    state["bread_try"] = time.time() + 60
    list_bread(cs, s)
    s = shot()
    if not s.find("shop_close", 0.75):
        close_popups(s)
        s = shot()
    return s


def cream_tile(s, lst):
    """The cream bowl in the barn list. Only its left part is compared: the count is drawn over the
    right part, and a two-digit count hides more of it than the one the picture was cut with."""
    t = tpl("barn_cream", s.s)
    tl = t[:, :int(t.shape[1] * 0.68)]
    x1, y1, x2, y2 = [int(v) for v in lst]
    reg = s.img[max(0, y1):y2, max(0, x1):x2]
    if reg.shape[0] < tl.shape[0] or reg.shape[1] < tl.shape[1]:
        return None
    r = cv2.matchTemplate(reg, tl, cv2.TM_CCOEFF_NORMED)
    _, mx, _, loc = cv2.minMaxLoc(r)
    if mx < 0.80:
        return None
    return (x1 + loc[0] + t.shape[1] / 2.0, y1 + loc[1] + t.shape[0] / 2.0, float(mx))


def list_cream(cs, s, keep, dry=False):
    """One crate of cream at the highest price: only what the barn has above `keep` (up to 10).
    dry=True goes through every step but does not press 'Put on sale'. Returns the number listed."""
    d = dairy_st()
    safe_touch(cs[0], cs[1], s, "new sale (cream)")
    sleep(0.7)
    s = shot()
    if sale_view(s) is None:
        problem("new-sale screen not recognised (cream)", "", s)
        close_one(s)
        return 0
    if sale_view(s) != "barn":
        for i in range(6):
            if i in (0, 3):
                x, y = sale_tab(s, "barn")
                safe_touch(x, y, s, "barn tab")
            sleep(0.45)
            s = shot()
            if sale_view(s) == "barn":
                break
        if sale_view(s) != "barn":
            problem("barn list did not open", "", s)
            close_one(s)
            return 0
    k = s.s
    lst = (185 * k, 95 * k, 535 * k, 520 * k)
    h = None
    for i in range(7):
        h = cream_tile(s, lst)
        if h and h[1] < 425 * k:
            break                                    # the whole tile with its number is in view
        if not hayday_in_front():
            break
        far = 120 if h else 200                      # seen at the bottom edge: just a little further
        TOUCH.swipe((int(360 * k), int(430 * k)), (int(360 * k), int((430 - far) * k)), duration=0.6)
        sleep(0.9)
        s = shot()
        h = None
    dbg(s, "c3_barn")
    if not h:
        log("no cream seen in the barn list")
        close_one(to_silo_tab(s))
        return 0
    x1, y1, x2, y2 = [int(v) for v in (h[0] - 5 * k, h[1] - 8 * k, h[0] + 82 * k, h[1] + 58 * k)]
    n = read_number(s.img[max(0, y1):y2, max(0, x1):x2])
    if n is None or n > 300:
        problem("cream count unreadable", "", s)
        close_one(to_silo_tab(s))
        return 0
    d["cream"] = n
    qty = min(10, n - keep)
    if qty <= 0:
        save_state()
        close_one(to_silo_tab(s))
        return 0
    safe_touch(h[0], h[1], s, "pick cream")
    sleep(0.45)
    s = shot()
    if not s.find("barn_cream", 0.66, region=(600 * k, 95 * k, 830 * k, 205 * k)):
        problem("cream was not selected", "", s)
        close_one(to_silo_tab(s))
        return 0
    for _ in range(min(n, 10) - qty):                # lower the amount so that `keep` stays in the barn
        TOUCH.tap(int(s.w * SALE_QTY_MINUS[0]), int(s.h * SALE_QTY_MINUS[1]))
        sleep(0.12)
    sleep(0.2)
    s = shot()
    pm = s.find("price_max", 0.74, region=(560 * k, 250 * k, 820 * k, 320 * k))
    x, y = (pm[0], pm[1]) if pm else s.P(*PRICE_MAX)
    safe_touch(x, y, s, "highest price")
    sleep(0.35)
    s = shot()
    dbg(s, "c4_price")
    if dry:
        close_one(to_silo_tab(s))
        return qty
    put = s.find("put_on_sale", 0.72)
    x, y = (put[0], put[1]) if put else s.P(*SALE_PUT)
    safe_touch(x, y, s, "put cream on sale")
    sleep(0.8)
    s = shot()
    if sale_view(s) is not None:
        problem("cream listing failed", "", s)
        close_one(to_silo_tab(s))
        failed()
        return 0
    d["cream"] = n - qty
    save_state()
    progress()
    log("%d cream put on sale at the highest price (%d kept in the barn)" % (qty, n - qty))
    step("cream_listed", qty=qty)
    return qty


def sell_cream(s):
    """Called inside the open shop: cream above CREAM_KEEP goes on sale, a good crate at a time."""
    if not DAIRY:
        return s
    d = dairy_st()
    if d["cream"] - CREAM_KEEP < CREAM_CRATE_MIN or time.time() < d.get("cream_try", 0):
        return s
    cs = s.find("create_sale", 0.65)
    if not cs:
        return s
    d["cream_try"] = time.time() + 600
    list_cream(cs, s, CREAM_KEEP)
    s = shot()
    if not s.find("shop_close", 0.75):
        close_popups(s)
        s = shot()
    return s


def reserve():
    """Wheat to keep: enough seed to replant every field, never less than KEEP_IN_SILO."""
    if LAYOUT.get("plots"):
        # fields never shrink: keep the largest count seen (estimates wobble when plots are hidden)
        state["plots"] = LAYOUT["plots"] if LIVE_FIELD else max(state.get("plots", 0), LAYOUT["plots"])
    if time.time() < VIS.get("wheat_wait", 0):
        return KEEP_IN_SILO + int(VIS.get("wheat_need", 20)) + 2     # a visitor waits for wheat: keep it for him
    return KEEP_IN_SILO


def want_sell():
    return state.get("silo_full") or state.get("wheat", 0) > reserve()


def sell(scr):
    stall = scr.find("shop_stall", 0.70)
    if not stall:
        return False
    safe_touch(stall[0], stall[1], scr, "shop")
    sleep(1.0)
    s = shot()
    dbg(s, "1_shop")
    if not s.find("shop_close", 0.75):
        failed()
        log("shop did not open")
        close_popups(s)
        return False
    sold_any = False
    for rnd in range(4):                     # crates sell almost instantly at 1 coin -> repeat
        # 1) collect every SOLD crate (frees the slot, gives the coins)
        got = 0
        for h in s.find_all("crate_sold", 0.72):
            safe_touch(h[0], h[1] + 20 * s.s, s, "collect sold crate")
            got += 1
            sleep(0.25)
        if got:
            log("collected %d sold crates" % got)
            step("coins", crates=got)
            progress()
            sleep(0.9)                        # the collected crates turn into free slots
            s = shot()
            if not s.find("shop_close", 0.75):
                close_popups(s)
                s = shot()
        if rnd == 0:
            s = sell_bread(s)                 # bread first, so it always gets a crate
            s = sell_cream(s)                 # cream above what is kept for visitors and trucks
        # 2) fill every free slot: the full crates in one fast go, the rest (a smaller last crate) carefully
        listed, s = fast_fill(s)
        if listed:
            sold_any = True
        while True:                           # list_one() reads the real silo count and stops at the reserve
            cs = s.find("create_sale", 0.65)
            if not cs or no_wheat_to_sell():
                break                          # counted already: no need to open an empty slot again
            if len(s.find_all("create_sale", 0.65)) >= 2:
                # more free slots have appeared (collected crates turn free a moment later): fast again
                more, s = fast_fill(s)
                if more:
                    listed += more
                    sold_any = True
                    continue
                cs = s.find("create_sale", 0.65)
                if not cs:
                    break
            if not list_one(cs, s):
                break
            listed += 1
            sold_any = True
            s = shot()
        if listed == 0:
            break
        sleep(1.0)                            # give buyers a moment, then collect again
        s = shot()
    if not s.find("create_sale", 0.65) and not s.find("crate_sold", 0.72):
        state["shop_full_until"] = time.time() + 120
        save_state()
    # 3) make sure one crate carries the free advert
    if PLACE_ADVERT:
        advertise_existing()
    s = shot()
    # 4) leave the shop
    x = s.find("shop_close", 0.75) or s.find("close_x", 0.75)
    if x:
        safe_touch(x[0], x[1], s, "close shop")
        sleep(0.6)
    close_popups()
    return sold_any


def advert_on_cooldown(s):
    """The free advert is used up: a '1 diamond' pill sits next to the advert icon."""
    return bool(s.find("ad_pill", 0.74) or s.find("ad_pill2", 0.74))


SALE_REL = {"item": (-72, 82), "price_min": (319, 222), "put": (367, 438)}   # offsets from "Silo Storage" title (960 px units)


def sale_pos(s, what, tpl_name, frac):
    """Button on the New Sale screen: by its picture, else relative to the title, else by screen fraction."""
    t = s.find(tpl_name, 0.72)
    if t:
        return t[0], t[1]
    ti = s.find("sale_title", 0.70)
    if ti:
        dx, dy = SALE_REL[what]
        return int(ti[0] + dx * s.s), int(ti[1] + dy * s.s)
    return s.P(*frac)


def close_one(s):
    """Close just the top window (the New Sale screen) with its X - not the shop behind it."""
    x = s.find("close_x", 0.75) or s.find("shop_close", 0.75)
    if x:
        safe_touch(x[0], x[1], s, "close sale window")
        sleep(0.7)


_last_count = {}


def counted(n):
    """Remember the wheat count just read in a New Sale window (wheat only grows by a harvest)."""
    _last_count.update({"n": n, "t": time.time(), "stale": False})


def no_wheat_to_sell():
    """The silo was counted since the last harvest and holds no more than the reserve:
    opening an empty shop slot again would only show the same number."""
    n = _last_count.get("n")
    return n is not None and not _last_count.get("stale", True) and n <= reserve() and not SEED_FIRST["on"]
SEED_FIRST = {"on": False, "rounds": 0}   # empty plots are waiting: read the silo, do not sell yet


SALE_QTY_MINUS = (595 / 960.0, 150 / 540.0)     # the "-" next to the amount in the New Sale window


def fast_fill(s):
    """Fill the free shop slots with wheat in one go.
    The count is read ONCE in the first New Sale window; from it and the number of free slots the
    full crates are worked out, and each is then listed with a fixed run of taps (slot - wheat -
    lowest price - put on sale). Per crate only one picture is taken, to be sure the New Sale
    window with the wheat really is open before anything inside it is tapped - so no tap can
    land on another window. A last crate smaller than SELL_QTY is left to the careful listing.
    Returns (crates listed, fresh shop picture)."""
    free = s.find_all("create_sale", 0.65)
    if len(free) < 2 or SEED_FIRST["on"] or no_wheat_to_sell():
        return 0, s
    if not safe_touch(free[0][0], free[0][1], s, "new sale"):
        return 0, s
    sleep(0.7)
    w = to_silo_tab(shot())
    tile = wheat_tile(w) if sale_view(w) == "silo" else None
    n = sale_wheat_count(w) if tile else None
    k = 0 if n is None else min(len(free), (n - reserve()) // SELL_QTY)
    if n is not None:
        counted(n)
        state["wheat"] = n
    if k < 1:
        if sale_view(w) is not None:
            close_one(w)
        return 0, shot()
    px, py = sale_pos(w, "price_min", "price_min", SALE_PRICE_MIN)
    ux, uy = sale_pos(w, "put", "put_on_sale", SALE_PUT)
    boxes = w.danger_boxes()
    def ok(x, y):
        return not any(x1 <= x <= x2 and y1 <= y <= y2 for x1, y1, x2, y2, _n in boxes)
    if not (ok(tile[0], tile[1]) and ok(px, py) and ok(ux, uy)):
        close_one(w)
        return 0, shot()
    done = 0
    t0 = time.time()
    for i in range(k):
        if i > 0:
            TOUCH.tap(int(free[i][0]), int(free[i][1]))        # a slot seen free in the shop picture
            sleep(0.45)
            w2 = shot()
            if sale_view(w2) != "silo" or gold_share(w2, tile) < GOLD_MIN:
                if sale_view(w2) is not None or w2.find("close_x", 0.75):
                    close_one(w2)                               # not the wheat list: stop, tap nothing in it
                break
        TOUCH.tap(int(tile[0]), int(tile[1]))                   # wheat
        sleep(0.22)
        TOUCH.tap(int(px), int(py))                             # lowest price
        sleep(0.15)
        TOUCH.tap(int(ux), int(uy))                             # put on sale
        sleep(0.5)
        done += 1
    s2 = shot()
    if sale_view(s2) is not None:                               # the last one did not go through
        close_one(s2)
        done = max(0, done - 1)
        s2 = shot()
    if done:
        left = n - done * SELL_QTY
        state["wheat"] = left
        state["silo_full"] = False
        counted(left)
        save_state()
        progress()
        log("listed %d crates of %d wheat at 1 coin in %.0f s (wheat left %d)" % (done, SELL_QTY, time.time() - t0, left))
        for _ in range(done):
            step("listed", qty=SELL_QTY)
    return done, s2


def list_one(cs, s):
    safe_touch(cs[0], cs[1], s, "new sale")
    sleep(0.7)
    s = to_silo_tab(shot())
    dbg(s, "2_newsale")
    if sale_view(s) != "silo":
        failed()
        problem("new-sale screen not recognised", "view: %s" % sale_view(s), s)
        close_one(s)
        return False
    tile = wheat_tile(s)
    if not tile:
        # no wheat picture in the list: never pick "the first item" blindly - it could be anything
        problem("wheat not seen in the silo list", "", s)
        close_one(s)
        return False
    n = sale_wheat_count(s)
    dbg(s, "2_newsale")
    if n is None and not state.get("silo_full"):
        problem("wheat count unreadable")
        close_one(s)
        return False
    exp = _last_count.get("n")
    if n is not None and exp is not None and time.time() - _last_count.get("t", 0) < 30 and n > exp + 3:
        log("wheat count read as %d but %d expected - using %d" % (n, exp, exp))
        n = exp
    if n is not None:
        counted(n)
        state["wheat"] = n
        if SEED_FIRST["on"] and n > 0:
            log("silo really has %d wheat - the empty plots get sown first, selling comes after" % n)
            save_state()
            close_one(s)
            return False
        if n <= reserve():
            log("silo has %d wheat - limit is %d, nothing to sell" % (n, reserve()))
            state["silo_full"] = False
            state["wheat"] = n
            save_state()
            close_one(s)
            return False
    safe_touch(tile[0], tile[1], s, "pick wheat")
    sleep(0.35)
    s = shot()
    if sale_view(s) != "silo":
        problem("sale window changed while listing wheat", "", s)
        close_one(s)
        return False
    qty = SELL_QTY
    if n is not None and n - reserve() < SELL_QTY:
        # fewer than a full crate above the limit: lower the amount so exactly the limit stays
        qty = max(1, n - reserve())
        for _ in range(min(n, SELL_QTY) - qty):
            TOUCH.tap(int(s.w * SALE_QTY_MINUS[0]), int(s.h * SALE_QTY_MINUS[1]))
            sleep(0.12)
        sleep(0.2)
        s = shot()
    x, y = sale_pos(s, "price_min", "price_min", SALE_PRICE_MIN)
    safe_touch(x, y, s, "price min")
    sleep(0.25)
    s = shot()
    x, y = sale_pos(s, "put", "put_on_sale", SALE_PUT)
    safe_touch(x, y, s, "put on sale")
    sleep(0.7)
    if sale_view(shot()) is not None:
        problem("listing failed")
        close_one(shot())
        failed()
        return False
    state["wheat"] = max(0, state.get("wheat", 0) - qty)
    if n is not None:
        counted(n - qty)
    state["silo_full"] = False
    save_state()
    progress()
    log("listed %d wheat at 1 coin (wheat left %s)" % (qty, state["wheat"] if n is None else n - qty))
    step("listed", qty=qty)
    return True


AD_EVERY = 300        # seconds between two free adverts in the game


def advertise_existing():
    """If no crate is advertised, open a wheat crate and use the free advert.
    Only taps: the crate, the newspaper toggle, the orange 'Create advertisement'
    button, and the red X. Never the diamond (clear sale) button."""
    s = shot()
    if not s.find("shop_close", 0.75):
        return False
    if time.time() < state.get("ad_free_at", 0):
        return False                              # the free advert is not back yet: no crate is opened to look
    # a crate that already carries the newspaper is left alone; when the free advert is back, the
    # next crate gets it (an old advert no longer brings buyers, and unsold crates block the shop)
    papers = s.find_all("ad_paper", 0.85)
    def plain(h):
        return not any(-110 * s.s < p[0] - h[0] < -15 * s.s and 15 * s.s < p[1] - h[1] < 115 * s.s for p in papers)
    # the crate that carried the advert last time comes last: it very likely still carries it
    last = state.get("ad_slot")
    def fresh(h):
        return not (last and abs(h[0] - last[0]) < 40 * s.s and abs(h[1] - last[1]) < 40 * s.s)
    bread = [(h[0], h[1] + 5 * s.s, "bread") for h in s.find_all("crate_bread", 0.80) if plain(h)]
    wheat = [(h[0], h[1] + 15 * s.s, "wheat") for h in s.find_all("crate_wheat", 0.60) if plain(h)]
    cands = sorted(bread[:1] + wheat, key=lambda c: (not fresh(c), c[2] != "bread"))[:4]
    if not cands:
        return False
    what = None
    for cx_, cy_, what in cands:                  # bread sells slowly at full price: it gets the advert first
        safe_touch(cx_, cy_, s, "open crate for advert")
        sleep(0.9)
        s = shot()
        dbg(s, "6_edit_sale")
        if not s.find("edit_title", 0.75):
            log("edit-sale popup not recognised (%s crate)" % what)
            close_popups(s)
            s = shot()
            if not s.find("shop_close", 0.75):
                return False
            continue
        if advert_on_cooldown(s):
            break
        if s.find("edit_adv_off", 0.80) or s.find("create_ad_on", 0.62) or s.find("create_ad_off", 0.62):
            break                                 # this crate can take the advert
        # "Advertised": this crate already has it (its newspaper mark can be hidden behind the
        # neighbour's picture in the shop corner). Close it and look at the next crate.
        log("advert: this %s crate is advertised already - trying the next crate" % what)
        x = s.find("close_x", 0.75)
        if x:
            safe_touch(x[0], x[1], s, "close edit sale")
            sleep(0.7)
        s = shot()
        if not s.find("shop_close", 0.75):
            return False
    else:
        state["ad_free_at"] = time.time() + 60
        save_state()
        return False
    slot = (float(cx_), float(cy_))
    ok = False
    if advert_on_cooldown(s):
        log("advert not available right now (cooldown) - not touching the diamond option")
        state["ad_free_at"] = time.time() + 60    # look again in a minute, not on every shop visit
        save_state()
        x = s.find("close_x", 0.75)
        if x:
            safe_touch(x[0], x[1], s, "close edit sale")
            sleep(0.6)
        return False
    adv = s.find("edit_adv_off", 0.80)
    if adv:
        safe_touch(adv[0], adv[1], s, "tick advertise")
        sleep(0.5)
        s = shot()
    btn = None
    cand = s.find("create_ad_on", 0.55) or s.find("create_ad_off", 0.55)
    if cand:
        x1, y1, x2, y2 = [int(v) for v in cand[3]]
        patch = s.img[max(0, y1):y2, max(0, x1):x2].reshape(-1, 3).astype(int)
        b_, g_, r_ = patch[:, 0].mean(), patch[:, 1].mean(), patch[:, 2].mean()
        if r_ - b_ > 70:                         # orange = active (free advert); grey = not available
            btn = cand
    if btn:
        safe_touch(btn[0], btn[1], s, "create advertisement")
        sleep(1.0)
        ok = True
        log("advert placed on a %s crate" % what)
        step("advert")
        state["ad_slot"] = slot
        state["ad_free_at"] = time.time() + AD_EVERY      # the game gives the next free advert after this
        save_state()
    else:
        log("advert not available right now (cooldown)")
        state["ad_free_at"] = time.time() + 60
        save_state()
    s = shot()
    if s.find("edit_title", 0.75):               # popup still open -> close with X only
        x = s.find("close_x", 0.75)
        if x:
            safe_touch(x[0], x[1], s, "close edit sale")
            sleep(0.6)
    dbg(shot(), "7_after_advert")
    return ok


# ----------------------------------------------------------------- main loop
# ----------------------------------------------------------------- dairy: feed crops -> cow feed -> milk -> cream
# Places are measured from the order board on the farm this was set up on (960 px units, zoomed out).
COWS = 5                    # cows in the pasture; one feeding needs this many sacks of cow feed
DY_AT = {"field": (-313, -56), "mill": (-216, 26), "dairy": (-71, -44), "cow": (5, -350)}
DY_L = (-383, -50)          # left corner of the 6 feed plots (3 x 2) behind the feed mill
DY_U, DY_V = (27.5, -13.8), (28.0, 13.8)       # one plot along the block's length / across it
SOY_STOCK, CORN_STOCK = 12, 6          # sow the feed crops only while the silo has fewer than this
SOY_SECONDS, CORN_SECONDS = 1200, 300
MILK_SECONDS, FEED_SECONDS, CREAM_SECONDS = 3600, 600, 1200
MILK_STOCK = 3              # cows are fed again only when no more milk than this waits in the barn


def dairy_st():
    d = state.setdefault("dairy", {})
    for k, v in (("next", 0), ("feed", 0), ("milk", 0), ("fed_at", 0), ("fed", -1), ("crop_at", 0),
                 ("mill_at", 0), ("cream_at", 0), ("cream", 0), ("soy", -1), ("corn", -1), ("soy_at", 0), ("corn_at", 0)):
        d.setdefault(k, v)
    return d


def dairy_due():
    return DAIRY and time.time() >= dairy_st()["next"]


def dy_find(s, name, thr=0.80, mask=False):
    """Exact-size match of a dairy picture on the full screenshot: (x, y) of its middle or None."""
    t = tpl(name, s.s)
    if mask:                               # white letters with a black edge over any background
        ti = t.astype(np.int16)
        m = cv2.dilate((((ti.min(2) > 215) | (ti.max(2) < 70)).astype(np.uint8)) * 255, np.ones((3, 3), np.uint8))
        r = cv2.matchTemplate(s.img, t, cv2.TM_CCORR_NORMED, mask=cv2.merge([m, m, m]))
        r[~np.isfinite(r)] = 0
        r[r > 1.01] = 0
    else:
        r = cv2.matchTemplate(s.img, t, cv2.TM_CCOEFF_NORMED)
    _, mx, _, loc = cv2.minMaxLoc(r)
    return (loc[0] + t.shape[1] // 2, loc[1] + t.shape[0] // 2) if mx >= thr else None


def dy_free_slots(s, small_slots):
    """Free production slots of the open mill/dairy menu: 'Empty' is written in each free one."""
    if dy_find(s, "dy_empty_big", 0.93, mask=True):
        return small_slots + 1                         # the first slot is free: nothing is being made
    t = tpl("dy_empty", s.s)
    ti = t.astype(np.int16)
    m = cv2.dilate((((ti.min(2) > 215) | (ti.max(2) < 70)).astype(np.uint8)) * 255, np.ones((3, 3), np.uint8))
    r = cv2.matchTemplate(s.img, t, cv2.TM_CCORR_NORMED, mask=cv2.merge([m, m, m]))
    r[~np.isfinite(r)] = 0
    r[r > 1.01] = 0
    n = 0
    for _ in range(small_slots):
        _, mx, _, loc = cv2.minMaxLoc(r)
        if mx < 0.95:
            break
        n += 1
        cv2.rectangle(r, (loc[0] - 30, loc[1] - 15), (loc[0] + 30, loc[1] + 15), 0, -1)
    return n


def dy_label(s, pt, off=None):
    """The stock number on the small white label next to a menu picture at `pt`. None if not readable."""
    img = s.img
    b, g, r = [img[:, :, i].astype(np.int16) for i in range(3)]
    wh = ((r > 225) & (g > 225) & (b > 205)).astype(np.uint8)
    n, lab, st, _c = cv2.connectedComponentsWithStats(wh, 8)
    best = None
    k = s.s
    for i in range(1, n):
        x, y, w, h, a = [int(v) for v in st[i]]
        if 50 * k <= w <= 76 * k and 30 * k <= h <= 42 * k and a > 0.55 * w * h:
            d = float(np.hypot(x + w / 2.0 - pt[0], y + h / 2.0 - pt[1]))
            if d < 80 * k and (best is None or d < best[0]):
                best = (d, (x, y, w, h))
    if best:
        x, y, w, h = best[1]
        return read_number(img[max(0, y - 3):y + h + 3, max(0, x - 3):x + w + 3], dark=True)
    if off:                                # the label touches something white (the cream bowl): fixed place
        x, y = int(pt[0] + off[0] * k), int(pt[1] + off[1] * k)
        return read_number(img[max(0, y - 23):y + 23, max(0, x - 37):x + 37], dark=True)
    return None


def grass_point(s, near=None):
    """A spot of plain grass (nothing on it, no button near it) closest to `near`."""
    im = s.img.astype(np.int16)
    b, g, r = im[:, :, 0], im[:, :, 1], im[:, :, 2]
    m = ((g > 140) & (g - r > 35) & (g - b > 60)).astype(np.float32)
    kk = int(41 * s.s) | 1
    solid = cv2.blur(m, (kk, kk)) > 0.97
    solid[:int(70 * s.s)] = False
    solid[-int(110 * s.s):] = False
    solid[:, :int(120 * s.s)] = False
    solid[:, -int(140 * s.s):] = False
    ys, xs = np.nonzero(solid)
    if not len(xs):
        return None
    nx, ny = near or (s.w / 2, s.h / 2)
    i = int(np.argmin((xs - nx) ** 2 + (ys - ny) ** 2))
    return int(xs[i]), int(ys[i])


def window_open(s):
    return bool(s.find("close_x", 0.75) or s.find("shop_close", 0.75) or red_x(s))


def to_grass():
    """Put a tool menu or a timer bar away with a tap on plain grass; a real window is closed with its X.
    Looks again afterwards: a bar with a diamond button must not stay on screen."""
    for near in ((250, 430), (520, 210), (330, 150)):
        s = shot()
        if window_open(s):
            close_popups(s)
            sleep(0.6)
            return
        gp = grass_point(s, (near[0] * s.s, near[1] * s.s))
        if gp:
            safe_touch(gp[0], gp[1], s, "grass")
        sleep(0.9)
        s = shot()
        if not s.danger_boxes() and not s.find("sickle2", 0.75) and not s.find("sickle", 0.75):
            return
        log("timer bar or menu still open - tapping grass again")


def dairy_view(ty, tx=650):
    """Slide the farm so that the order board stands at (tx, ty). Returns (screen, board or None)."""
    close_popups()
    for _ in range(3):
        s = shot()
        brd = s.find("order_board", 0.70)
        if not brd:
            if not view_ok(s):
                zoom_out()
            s = shot()
            brd = s.find("order_board", 0.70)
            if not brd:
                return s, None
        k = s.s
        dx, dyy = tx * k - brd[0], ty * k - brd[1]
        if abs(dyy) < 25 * k and abs(dx) < 60 * k:
            return s, brd
        gp = grass_point(s, (480 * k - dx / 2.0, 250 * k - dyy / 2.0))
        if not gp or not hayday_in_front():
            return s, None
        x2 = max(130 * k, min(830 * k, gp[0] + dx))
        y2 = max(75 * k, min(425 * k, gp[1] + dyy))
        dev.shell("input swipe %d %d %d %d 900" % (gp[0], gp[1], int(x2), int(y2)))
        sleep(1.6)
    s = shot()
    brd = s.find("order_board", 0.70)
    ok = brd and abs(ty * s.s - brd[1]) < 45 * s.s and abs(tx * s.s - brd[0]) < 110 * s.s
    return s, (brd if ok else None)


def dy_pt(brd, s, i, j):
    """Screen point of place (i, j) on the feed block: i runs 0..3 along its 3 plots, j 0..2 across its 2
    rows; (0.5, 0.5) is the middle of the first plot. Places below 0 or beyond 3 / 2 lie outside it."""
    k = s.s
    return (brd[0] + (DY_L[0] + i * DY_U[0] + j * DY_V[0]) * k, brd[1] + (DY_L[1] + i * DY_U[1] + j * DY_V[1]) * k)


DY_PATH = {"all": [(-0.5, -0.5), (0.5, 0.5), (0.5, 1.5), (1.5, 1.5), (1.5, 0.5), (2.5, 0.5), (2.5, 1.5), (3.6, 1.5)],
           "soy": [(-0.5, -0.5), (0.5, 0.5), (0.5, 1.5), (1.5, 1.5), (1.5, 0.5), (1.5, -0.7)],
           "corn": [(3.6, -0.6), (2.5, 0.5), (2.5, 1.5), (3.6, 1.5)]}
DY_TAP = {"soy": (0.5, 0.5), "corn": (2.5, 1.5)}


def dy_drag(tool, brd, s, which):
    """Drag a tool from its menu picture over the plots of `which`. The way in and out runs outside the
    block, so no other plot is touched (a seed would be sown on every empty plot the finger crosses)."""
    pts = [dy_pt(brd, s, i, j) for i, j in DY_PATH[which]]
    k = s.s
    # where is the tool, seen from the block?  j < 0 is the open side all ways in start from
    rx, ry = (tool[0] - brd[0]) / k - DY_L[0], (tool[1] - brd[1]) / k - DY_L[1]
    det = DY_U[0] * DY_V[1] - DY_U[1] * DY_V[0]
    tj = (DY_U[0] * ry - DY_U[1] * rx) / det
    via = []
    if tj > -0.4:                                      # the tool is not on the open side: go up first
        via = [(tool[0], min(tool[1], dy_pt(brd, s, 3, 0)[1] - 30 * k))]
    drag_path([tool] + via + pts + pts[::-1])


def dy_plot(brd, s, crop):
    """Tap the first plot of a crop's part of the feed block. Returns (kind, tool, screen, board):
    kind "sickle" / "seed" / "growing"; screen and board as they are with the menu open."""
    p = dy_pt(brd, s, *DY_TAP[crop])
    if not safe_touch(p[0], p[1], s, "feed plot"):
        return "growing", None, s, brd
    sleep(1.2)
    m = shot()
    b1 = m.find("order_board", 0.70)
    for _ in range(4):                                 # the camera slides when a menu opens: wait for it
        sleep(0.25)
        m = shot()
        b2 = m.find("order_board", 0.70)
        if b1 and b2 and abs(b1[0] - b2[0]) + abs(b1[1] - b2[1]) < 3:
            break
        b1 = b2
    nb = m.find("order_board", 0.70)
    sk = m.find("sickle2", 0.75) or m.find("sickle", 0.75)
    if sk and nb:
        x1, y1, x2, y2 = sk[3]
        return "sickle", (x1 + (x2 - x1) * 0.30, y1 + (y2 - y1) * 0.30), m, nb
    if window_open(m):
        close_popups(m)
        return "growing", None, m, nb or brd
    if nb and (dy_find(m, "dy_seed_soy", 0.80) or dy_find(m, "dy_seed_corn", 0.80)):
        return "seed", None, m, nb
    if sk or dy_find(m, "dy_seed_soy", 0.80):
        problem("order board hidden by the tool menu", "feed plots skipped this time", m)
    return "growing", None, m, nb or brd


def dairy_field():
    """Cut the feed crops that are ripe and sow again - only while the silo is short of them."""
    d = dairy_st()
    for crop, pic, limit, grow, plots in (("corn", "dy_seed_corn", CORN_STOCK, CORN_SECONDS, 2),
                                          ("soy", "dy_seed_soy", SOY_STOCK, SOY_SECONDS, 4)):
        if time.time() < d[crop + "_at"]:
            continue
        s, brd = dairy_view(300)
        if not brd:
            break
        kind, tool, m, nb = dy_plot(brd, s, crop)
        if kind == "sickle":
            dy_drag(tool, nb, m, "all")
            log("dairy: feed crops cut")
            step("dairy_cut")
            progress()
            sleep(2.0)
            if window_open(shot()):
                close_popups()
            s, brd = dairy_view(300)
            if not brd:
                break
            kind, tool, m, nb = dy_plot(brd, s, crop)
        d[crop + "_at"] = time.time() + 300            # growing, or nothing to do: look again later
        if kind == "seed":
            for nm, key in (("dy_seed_soy", "soy"), ("dy_seed_corn", "corn")):
                pt = dy_find(m, nm, 0.80)
                v = dy_label(m, pt) if pt else None
                if v is not None:
                    d[key] = v
            ic = dy_find(m, pic, 0.80)
            have = d[crop]
            if ic and have != 0 and have < limit:
                dy_drag(ic, nb, m, crop)
                sleep(1.3)
                to_grass()
                s, brd = dairy_view(300)
                if not brd:
                    break
                k2 = dy_plot(brd, s, crop)[0]          # sown? then the plot answers with its timer now
                if k2 == "seed":
                    problem("feed crop was not sown", crop, shot())
                    d[crop + "_at"] = time.time() + 120
                else:
                    n = plots if have < 0 else min(plots, have)
                    if have > 0:
                        d[crop] = have - n
                    d[crop + "_at"] = time.time() + grow + 10
                    log("dairy: %s sown" % crop)
                    step("dairy_sow", crop=crop)
                    progress()
            else:
                d[crop + "_at"] = time.time() + 900    # enough in the silo: the plots rest
        save_state()
        to_grass()
    d["crop_at"] = min(d["soy_at"], d["corn_at"])
    save_state()


def dairy_mill():
    """Collect finished cow feed and start only as many batches as the next feeding needs."""
    d = dairy_st()
    s, brd = dairy_view(300)
    if not brd:
        return
    k = s.s
    ic = None
    for _ in range(3):                                 # a tap on a mill with finished feed only collects it
        safe_touch(brd[0] + DY_AT["mill"][0] * k, brd[1] + DY_AT["mill"][1] * k, s, "feed mill")
        sleep(1.5)
        s = shot()
        if window_open(s):
            close_popups(s)
            return
        ic = dy_find(s, "dy_mill_feed", 0.80)
        if ic:
            break
        brd = s.find("order_board", 0.70) or brd
    if not ic:
        problem("feed mill menu did not open", "", s)
        to_grass()
        return
    v = dy_label(s, ic)
    if v is not None:
        d["feed"] = v
    free = dy_free_slots(s, 2)
    busy = 3 - free
    need = COWS - d["feed"] - 3 * busy
    if d["milk"] > MILK_STOCK + COWS:
        need = 0                                       # plenty of milk waiting: no new feed for now
    want = min(free, (need + 2) // 3) if need > 0 else 0
    if d["soy"] >= 0 and d["corn"] >= 0:
        want = min(want, d["soy"] // 2, d["corn"])
    made = 0
    for _ in range(want):
        drag_path([ic, (ic[0] + 80 * k, ic[1] + 15 * k), (ic[0] + 160 * k, ic[1] + 25 * k)])
        sleep(1.4)
        s = shot()
        if window_open(s):                             # "not enough resources": never the diamond button
            close_popups(s)
            d["soy"] = min(d["soy"], 1) if d["soy"] >= 0 else d["soy"]
            break
        f2 = dy_free_slots(s, 2)
        if f2 >= free:
            break                                      # nothing went in
        free = f2
        made += 1
        d["soy"] = max(0, d["soy"] - 2) if d["soy"] >= 0 else d["soy"]
        d["corn"] = max(0, d["corn"] - 1) if d["corn"] >= 0 else d["corn"]
        ic = dy_find(s, "dy_mill_feed", 0.80) or ic
    busy = 3 - free if not window_open(s) else busy + made
    d["mill_at"] = time.time() + FEED_SECONDS * busy + 5 if busy else 0
    d["mill_look"] = time.time() + (300 if not busy and d["feed"] < COWS else 0)   # no crops yet: later
    if made:
        log("dairy: %d batch(es) of cow feed started (feed in the barn: %d)" % (made, d["feed"]))
        step("dairy_feed_made", batches=made)
        progress()
    save_state()
    to_grass()


def dy_cow_path(brd, s):
    """Rows over the whole cow pasture (the cows walk about in it), seen from the order board."""
    k = s.s
    pts = []
    for i, gy in enumerate(range(-410, -312, 9)):
        y = max(14 * k, brd[1] + gy * k)
        row = [(brd[0] - 120 * k, y), (brd[0] + 90 * k, y)]
        pts += row if i % 2 == 0 else row[::-1]
    return pts


def dairy_cows():
    """Collect the milk when it is ready, then feed the cows (only all of them at once)."""
    d = dairy_st()
    now = time.time()
    milk_due = d["fed"] != 0 and now >= d["fed_at"] + MILK_SECONDS
    # the dairy turns 3 milk an hour into cream, the cows give 5: feed them again only when the milk
    # in the barn is nearly used up - otherwise milk piles up and fills the barn
    feed_due = d["feed"] >= COWS and (d["fed"] <= 0 or milk_due) and d["milk"] <= MILK_STOCK
    if not (milk_due or feed_due):
        return
    for job in ("milk", "feed"):
        if (job == "milk" and not milk_due) or (job == "feed" and not feed_due):
            continue
        s, brd = dairy_view(430)
        if not brd:
            return
        k = s.s
        safe_touch(brd[0] + DY_AT["cow"][0] * k, brd[1] + DY_AT["cow"][1] * k, s, "cow")
        sleep(1.4)
        s = shot()
        if window_open(s):
            close_popups(s)
            return
        brd = s.find("order_board", 0.70) or brd
        tool = dy_find(s, "dy_cow_bucket" if job == "milk" else "dy_cow_feed", 0.80)
        if not tool:
            if job == "feed" and dy_find(s, "dy_cow_bucket", 0.80):
                d["feed"] = 0                          # the sack is grey: no feed in the barn after all
            else:
                problem("cow menu did not open", job, s)
            to_grass()
            continue
        before = dy_label(s, tool) if job == "feed" else None
        pts = dy_cow_path(brd, s)
        drag_path([tool] + pts + pts[::-1] + ([tool] if job == "milk" else []))
        sleep(1.5)
        s2 = shot()
        if window_open(s2):
            close_popups(s2)
        if job == "milk":
            got = d["fed"] if d["fed"] > 0 else COWS   # not known (first visit): the dairy will show it
            d["milk"] += got
            d["fed"] = 0
            log("dairy: milk collected")
            step("dairy_milk", cows=got)
        else:
            after = dy_label(s2, tool)                 # the sack's label: what is left in the barn
            n = before - after if before is not None and after is not None and before >= after else COWS
            if before == 0:
                d["feed"] = 0                          # no feed in the barn after all
                save_state()
                to_grass()
                continue
            if n <= 0:
                d["fed_at"] = time.time() - MILK_SECONDS + 600     # nobody was hungry: milk first, soon
                d["fed"] = COWS
                save_state()
                to_grass()
                continue
            d["feed"] = after if after is not None else max(0, d["feed"] - n)
            d["fed"] = n
            d["fed_at"] = time.time()
            log("dairy: %d cows fed - milk in 60 min" % n)
            step("dairy_cows_fed", cows=n)
        progress()
        save_state()
        to_grass()


def dairy_cream():
    """Collect finished cream and put the milk that is in the barn into the dairy."""
    d = dairy_st()
    s, brd = dairy_view(300)
    if not brd:
        return
    k = s.s
    ic = None
    for _ in range(3):                                 # a tap on a dairy with finished cream only collects it
        safe_touch(brd[0] + DY_AT["dairy"][0] * k, brd[1] + DY_AT["dairy"][1] * k, s, "dairy")
        sleep(1.5)
        s = shot()
        if window_open(s):
            close_popups(s)
            return
        ic = dy_find(s, "dy_cream", 0.80)
        if ic:
            break
        brd = s.find("order_board", 0.70) or brd
    if not ic:
        problem("dairy menu did not open", "", s)
        to_grass()
        return
    v = dy_label(s, ic, off=(-57, -36))
    if v is not None:
        d["cream"] = v
    free = dy_free_slots(s, 1)
    made = 0
    for _ in range(min(free, d["milk"])):
        drag_path([ic, (ic[0] + 20 * k, ic[1] + 90 * k), (ic[0] + 35 * k, ic[1] + 175 * k)])
        sleep(1.4)
        s = shot()
        if window_open(s):                             # no milk after all: close with the X, never diamonds
            close_popups(s)
            d["milk"] = 0
            break
        f2 = dy_free_slots(s, 1)
        if f2 >= free:
            break
        free = f2
        made += 1
        d["milk"] -= 1
        ic = dy_find(s, "dy_cream", 0.80) or ic
    busy = 2 - free
    d["cream_at"] = time.time() + CREAM_SECONDS * (1 if d["milk"] > 0 else busy) + 5 if busy else 0
    if made:
        log("dairy: %d cream started (cream in the barn: %d, milk left: %d)" % (made, d["cream"], d["milk"]))
        step("dairy_cream_made", n=made)
        progress()
    save_state()
    to_grass()


def dairy_round():
    """One visit to whatever is due in the dairy chain. Short, so the wheat is never kept waiting long."""
    d = dairy_st()
    now = time.time()
    try:
        if now >= d["crop_at"]:
            dairy_field()
        if (d["mill_at"] and now >= d["mill_at"]) or (d["feed"] < COWS and not d["mill_at"]
                                                      and now >= d.get("mill_look", 0)):
            dairy_mill()
        dairy_cows()
        if ((d["cream_at"] and time.time() >= d["cream_at"]) or (d["milk"] > 0 and not d["cream_at"])
                or not d.get("seen_dairy")):
            d["seen_dairy"] = 1
            dairy_cream()
    finally:
        now = time.time()
        times = [d["crop_at"]]
        if d["mill_at"]:
            times.append(d["mill_at"])
        elif d["feed"] < COWS:
            times.append(d.get("mill_look", 0))
        if d["cream_at"]:
            times.append(d["cream_at"])
        if d["fed"] != 0:
            times.append(d["fed_at"] + MILK_SECONDS)
        d["next"] = min(max(now + 60, min(times)), now + 900)
        save_state()
        close_popups()
        s = shot()
        if not view_ok(s):
            recenter() if s.find("shop_stall", 0.68) else zoom_out()


def field_state(scr, path):
    """(ripe fraction, empty fraction) of the WHOLE wheat field area in this picture -
    also the parts the sweep did not pass over, so a missed row cannot go unnoticed."""
    fm = field_mask(scr)
    n_, lab_, st_, _c = cv2.connectedComponentsWithStats(fm, 8)
    ids = set()
    for x, y in path[::3]:
        if 0 <= int(x) < fm.shape[1] and 0 <= int(y) < fm.shape[0] and lab_[int(y), int(x)]:
            ids.add(int(lab_[int(y), int(x)]))
    if not ids:
        return path_state(scr, path)
    blk = np.isin(lab_, list(ids))
    area = float(blk.sum()) + 1
    rm = (scr.ripe_mask() > 0) & blk
    busy = ((scr.ripe_mask() | growing_mask(scr)) > 0) & blk
    empty = (scr.soil_mask() > 0) & blk & ~busy
    return rm.sum() / area, empty.sum() / area


def path_state(scr, path):
    """Fractions of sweep points that are ripe / empty."""
    rm, sm = scr.ripe_mask(), scr.soil_mask()
    busy = rm | growing_mask(scr)
    r = int(6 * scr.s)
    ripe = sum(1 for p in path if near(rm, p, r) > 0.4)
    empty = sum(1 for p in path if near(sm, p, r) > 0.35 and near(busy, p, r) < 0.1)
    return ripe / float(len(path)), empty / float(len(path))


_instance_lock = None


_paused = {"on": False}


def user_pause():
    """Android app only: while the floating menu or the app's own screen is open the game is covered,
    so the bot waits (no taps, no screenshots) and carries on when it is closed."""
    if not ANDROID_HOME:
        return False
    now = time.time()
    on = False
    for name in ("pause_menu.flag", "pause_panel.flag"):
        try:
            if now - os.path.getmtime(os.path.join(PARENT, name)) < 600:    # a forgotten flag expires
                on = True
        except OSError:
            pass
    if on != _paused["on"]:
        _paused["on"] = on
        log("paused - the bot menu / app screen is open" if on else "menu closed - carrying on")
    if on:
        HEART["t"] = time.time()
        progress()
        time.sleep(0.5)
    return on


def single_instance():
    """Only ONE bot may drive the emulator. Two bots (e.g. the .exe and the .py one, or two folders)
    kill each other's touch engine over and over. A second bot waits here until the first one stops."""
    global _instance_lock
    told = False
    while True:
        try:
            s = _socket.socket()
            if os.name != "nt":               # Linux/Android: allow re-binding right after the last bot ended
                s.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", 47653))
            s.listen(8)
            _instance_lock = s

            def _answer(srv=s):               # the control panel knocks here to see that the bot is alive
                while True:
                    try:
                        c, _a = srv.accept()
                        c.close()
                    except Exception:
                        time.sleep(1)
            _th.Thread(target=_answer, daemon=True).start()
            return
        except OSError:
            if not told:
                log("ANOTHER BOT IS ALREADY RUNNING on this PC - this one waits. Stop the other bot first.")
                told = True
            if os.path.exists(os.path.join(PARENT, "stop.flag")):
                os._exit(0)
            HEART["t"] = time.time()
            time.sleep(5)


def main():
    single_instance()
    load_settings(first=True)
    try:
        w, h = dev.get_current_resolution()
        log("started. screen %dx%d, wheat: %s" % (max(w, h), min(w, h), state.get("wheat")))
    except Exception:
        log("started. wheat:", state.get("wheat"))
    if RESTART_ON_START:
        restart_hayday("fresh start")
    else:
        zoom_out(force=True)
    last_zoom = time.time()
    last_probe = 0
    waiting_logged = 0
    no_path = 0
    lost = 0
    after_cut = 0
    quick = 0
    cuts_in_row = 0
    err_last = {}
    hang_file = open(os.path.join(PARENT, "hang_trace.txt"), "a")
    faulthandler.enable(file=hang_file, all_threads=True)
    while True:
        HEART["t"] = time.time()
        if os.path.exists(os.path.join(PARENT, "stop.flag")):
            log("stop flag seen - exiting")
            os._exit(0)
        if user_pause():
            continue
        load_settings()
        faulthandler.cancel_dump_traceback_later()
        faulthandler.dump_traceback_later(120, repeat=False, file=hang_file)
        try:
            if not check_health():
                log("waiting - Hay Day is not the app on screen")
                sleep(3)
                continue
            close_popups()
            scr = shot()
            if not view_ok(scr):
                scr = recenter() if scr.find("shop_stall", 0.68) else zoom_out()
                last_zoom = time.time()
            elif time.time() - last_zoom > 45:
                scr = fit_view(scr)
                last_zoom = time.time()
            if state.get("silo_full") and time.time() >= state.get("shop_full_until", 0):
                state["last_shop"] = time.time()
                sell(scr)
                continue
            path = sweep(scr)
            if not path:
                menu_open = (scr.find("sickle2", 0.80) or scr.find("sickle", 0.80)
                             or seed_menu_open(scr))
                if menu_open and LAYOUT.get("good"):
                    # an open sickle/seed menu hides the puppet: take the last good sweep and move it
                    # by as much as the camera has moved since then
                    gimg, gpath = LAYOUT["good"]
                    M = cam_move(gimg, scr.img)
                    if M is None:
                        problem("camera movement unknown", "menu open, puppet hidden", scr)
                        path = gpath
                    else:
                        path = move_path(gpath, M)
                    LAYOUT["pre_shifted"] = True
                    last_probe = 0
                else:
                    no_path += 1
                    if no_path >= 4:
                        no_path = 0
                        lost = lost + 1
                        problem("puppet or fields not in view", "re-centering (try %d)" % lost, scr)
                        if lost >= 4:
                            lost = 0
                            restart_hayday("could not find the puppet and fields")
                        else:
                            recenter()
                        last_zoom = time.time()
                    sleep(1)
                    continue
            no_path = 0
            lost = 0
            if time.time() - last_probe >= PROBE_EVERY and (time.time() >= GROW["at"] or last_probe == 0):
                last_probe = time.time()
                GROW["at"] = 0
                if SEED_FIRST["on"] and SEED_FIRST["rounds"] < 1 and state.get("wheat", 0) > 0:
                    # the shop showed the real wheat count: sow the plots that are still empty
                    SEED_FIRST["rounds"] += 1
                    SEED_FIRST["on"] = False
                    k2, tool2, _p = probe(scr, path, want="empty")
                    if k2 == "seed":
                        log("sowing the remaining empty plots (silo has %d wheat)" % state.get("wheat", 0))
                        spot_sweep(tool2, scr, path, "empty")
                        wait_settle(2.5, "seed animation")
                        step("sow", extra="remaining plots")
                    else:
                        close_popups()
                    state["last_shop"] = time.time()
                    sell(shot())
                    last_probe = time.time()
                    continue
                if cuts_in_row >= 3:
                    # cut 3 times in a row and wheat is still "there": do not loop - sow what is empty now
                    problem("harvest keeps repeating", "sowing the empty plots instead", scr)
                    cuts_in_row = 0
                    kind, tool, p0 = probe(scr, path, want="empty")
                    if kind != "seed":
                        close_popups()
                        last_probe = time.time()
                        continue
                else:
                    kind, tool, p0 = probe(scr, path)
                if kind == "seed":
                    exact = lock_outline(scr, p0)        # bare field: take its exact outline for the sweep
                    if exact:
                        path = exact
                if kind in ("sickle", "seed"):
                    path = after_menu(scr, path)
                if kind is None:
                    problem("probe not possible", "no plot found to tap", scr)
                if kind in ("sickle", "seed") and LAYOUT.get("on_field", 1) < 0.60:
                    problem("sweep off the field", "only %d%% of the sweep lies on field" % (LAYOUT["on_field"] * 100), scr)
                if kind == "sickle":
                    log("probe plot is ripe - cutting the whole field grid")
                    if p0:
                        path = ripe_replan(path, p0)
                    t0 = time.time()
                    double_sweep(tool, path)
                    log("harvest sweep done (%.1fs)" % (time.time() - t0))
                    _last_count["stale"] = True        # new wheat came in: the silo is counted again
                    progress()
                    state["wheat"] = min(150, state.get("wheat", 0) + 2 * max(1, state.get("plots", 0) or 10))
                    save_state()
                    s3 = wait_settle(why="XP stars")
                    # check: is any wheat still standing? then cut again, starting on a plot that was missed
                    for attempt in range(2):
                        if s3.find("silo_full", 0.70):
                            break
                        pth = sweep(s3) or path
                        left = field_state(s3, pth)[0]
                        if left <= 0.03:
                            if attempt:
                                step("retry_ok", what="harvest")
                            break
                        problem("harvest incomplete", "%d%% of the field still ripe (try %d)" % (left * 100, attempt + 1), s3)
                        try:
                            shutil.copyfile(os.path.join(DBG_DIR, "last_drag.jpg"),
                                            os.path.join(DBG_DIR, time.strftime("%H%M%S") + "_harvest_drag.jpg"))
                        except Exception:
                            pass
                        k2, tool2, _p = probe(s3, pth, want="ripe")
                        if k2 != "sickle":
                            close_popups()
                            break
                        spot_sweep(tool2, s3, pth, "ripe", whole=left > 0.20)
                        s3 = wait_settle(why="XP stars")
                    step("harvest", seconds="%.1f" % (time.time() - t0))
                    cuts_in_row += 1
                    SEED_FIRST.update({"on": False, "rounds": 0})
                    if s3.find("silo_full", 0.70):
                        close_popups(s3)
                        state["last_shop"] = time.time()
                        sell(shot())
                        continue
                    if VISITOR_DEALS and time.time() < VIS.get("wheat_wait", 0):
                        VIS["hold"] = []             # the silo is at its fullest now: serve the waiting
                        VIS["next"] = 0              # wheat visitor before anything is sown or sold
                        visitor_round(shot())
                    last_probe = 0                   # probe again right away: now it should be empty
                    after_cut = time.time() + 25     # until then a "growing" answer is not believed
                    continue
                if kind == "seed":
                    cuts_in_row = 0
                    after_cut = 0
                    seeds = int(state.get("wheat", 0))
                    plots = max(1, LAYOUT.get("plots", 0) or state.get("plots", 0) or 1)
                    t0 = time.time()
                    full_sow = seeds >= plots + 2
                    if seeds >= plots + 2:
                        log("probe plot is empty - sowing the whole field grid")
                        double_sweep(tool, path)
                    elif seeds > 0:
                        # not enough seed for every plot: drag only as far as the seed lasts,
                        # otherwise the empty finger keeps moving and drags the whole map around
                        part = path[:max(2, int(len(path) * seeds / float(plots) * 0.9))]
                        log("only ~%d wheat for %d plots - sowing just the first part of the grid" % (seeds, plots))
                        drag_path([tool] + compress(part))
                        if SEED_FIRST["rounds"] < 1:
                            SEED_FIRST["on"] = True      # the count is only an estimate: check the real silo next
                    else:
                        log("no wheat left to sow - waiting for coins/harvest")
                        close_popups()
                        sleep(2)
                        continue
                    state["wheat"] = max(0, seeds - plots)
                    save_state()
                    log("planting sweep done (%.1fs)" % (time.time() - t0))
                    progress()
                    s4 = wait_settle(2.5, "seed animation")
                    # check: are plots still empty although there was enough seed? sow them too
                    for attempt in range(2):
                        if not full_sow:
                            break
                        pth = sweep(s4) or path
                        left = field_state(s4, pth)[1]
                        if left <= 0.10:
                            if attempt:
                                step("retry_ok", what="sow")
                            break
                        problem("sowing incomplete", "%d%% of the field still empty (try %d)" % (left * 100, attempt + 1), s4)
                        k2, tool2, _p = probe(s4, pth, want="empty")
                        if k2 != "seed":
                            close_popups()
                            break
                        spot_sweep(tool2, s4, pth, "empty", whole=left > 0.20)
                        s4 = wait_settle(2.5, "seed animation")
                    step("sow", seconds="%.1f" % (time.time() - t0), full=full_sow)
                    if VISITOR_DEALS and time.time() >= VIS["next"]:
                        visitor_round(shot())
                    if bakery_due() and full_sow:
                        bakery_cycle(shot())         # spare wheat -> bread, before the rest is sold
                    state["last_shop"] = time.time()
                    sell(shot())                     # collect coins, fill crates, advert, come back
                    if SEED_FIRST["on"]:
                        last_probe = 0               # real count known now: go and sow the rest at once
                    continue
                if kind == "growing" and (time.time() < after_cut or
                                           (state.get("wheat", 0) > 0 and field_state(scr, path)[1] > 0.30)):
                    # the field was just cut / is plainly bare, so the seed menu must come:
                    # the tap was swallowed by an animation - tap again in a moment, not in 10 s
                    quick += 1
                    PROBE_ALT["n"] = quick
                    if GROW["seen"] and time.time() >= after_cut:
                        quick = 9                    # a timer bar is showing: the field really is growing
                    if quick <= 4:
                        GROW["at"] = 0
                        if quick == 3:
                            problem("seed menu late after harvest", "retry %d" % quick, shot())
                        sleep(0.25)
                        last_probe = 0
                        continue
                if kind != "growing" or quick > 4:
                    quick = 0
                    PROBE_ALT["n"] = 0
                if kind == "growing":
                    if GROW["at"] > time.time():
                        log("wheat is ripe in %d s - coming back exactly then (visitors/oven/shop meanwhile)"
                            % int(GROW["at"] - time.time()))
                        waiting_logged = time.time()
                    elif not waiting_logged or time.time() - waiting_logged > 30:
                        log("probe plot still growing - wheat not ready")
                        waiting_logged = time.time()
                    sleep(1.0)                       # let the timer bubble close by itself
            # waiting for the crop: visitors, the oven, the shop
            if VISITOR_DEALS and time.time() >= VIS["next"]:
                if visitor_round(shot()):
                    continue
            # waiting for the crop: (continued)
            if bakery_due():
                sb = shot()
                bb = bakery_pos(sb)
                if bb and (bread_waiting(sb, bb) or spare_loaves() > 0):
                    bakery_cycle(sb)
                    continue
                state["bake_next"] = time.time() + 20
            if dairy_due() and (GROW["at"] - time.time() > 45 or time.time() - dairy_st()["next"] > 150):
                dairy_round()
                last_zoom = time.time()
                continue
            if time.time() - state.get("last_shop", 0) > 45 and time.time() >= state.get("shop_full_until", 0):
                state["last_shop"] = time.time()
                sc2 = shot()
                p2 = sweep(sc2) or path
                if field_state(sc2, p2)[1] > 0.30 and state.get("wheat", 0) > 0:
                    log("fields are empty and waiting for seed - sowing comes before selling")
                    last_probe = 0
                    continue
                sell(sc2)
                continue
            sleep(1)
        except KeyboardInterrupt:
            break
        except Exception as e:
            import traceback
            tb = traceback.extract_tb(e.__traceback__)
            where = " > ".join("%s:%d" % (f.name, f.lineno) for f in tb[-4:])
            _dbg_write("problems.txt", traceback.format_exc())
            same = (repr(e), where) == err_last.get("k")
            err_last["k"] = (repr(e), where)
            err_last["n"] = err_last.get("n", 0) + 1 if same else 1
            if not is_connection_error(e):
                try:
                    problem("error", "%r at %s (x%d)" % (e, where, err_last["n"]))
                except Exception:
                    log("error:", repr(e), "at", where)
                if err_last["n"] >= 3:               # the same error again and again: start clean
                    err_last["n"] = 0
                    close_popups()
                    restart_hayday("the same error happened 3 times")
            if is_connection_error(e):
                reconnect()
                restart_hayday("LDPlayer was restarted")
            sleep(2)


if __name__ == "__main__":
    main()
