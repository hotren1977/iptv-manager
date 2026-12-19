#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
IPTV管理 - Windows 桌面软件
================================================
由 m3u-checker 改造：深色电视墙风格（参考空间「IPTV频道管理」），
双页签「播放频道 / 频道库」。

播放频道：导入在线 m3u URL 或本地 m3u/m3u8 文件，搜索/分组筛选，
并发检测有效性（分片验证），删除失效，导出 m3u，双击详情编辑，
PotPlayer 播放。
频道库：本地文件 data/channels.json（首次运行自动生成种子库：
565 非大陆 + 129 国内），增删改、搜索、分组筛选、导入/导出。
图标：本地 logo/land（国内）+ logo/out（非国内），结构同 clashrule。

打包 EXE（Windows）:
    pip install requests Pillow pyinstaller
    pyinstaller --onefile --windowed --name IPTVManager iptv_manager.py
    （中文名也可：--name IPTV管理，个别环境对中文 exe 名兼容差，推荐英文名）
运行目录需带 data/ 与 logo/ 文件夹（与 exe 同级）。
"""
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor, as_completed
from tkinter import filedialog, messagebox, ttk
from urllib.parse import unquote, urljoin

try:
    import requests
    HAS_REQUESTS = True
except ImportError:
    HAS_REQUESTS = False

try:
    from PIL import Image, ImageTk
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

APP_NAME = "IPTV管理"
BASE_DIR = os.path.dirname(os.path.abspath(
    sys.executable if getattr(sys, "frozen", False) else __file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
LIB_PATH = os.path.join(DATA_DIR, "channels.json")
LOGO_DIR = os.path.join(BASE_DIR, "logo")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
STATUS_TEXT = {"pending": "未测试", "testing": "测试中…",
               "ok": "有效", "fail": "失效"}
MEDIA_CT = ("mpegurl", "mp2t", "mp4", "octet-stream",
            "video/", "audio/", "application/vnd.apple")

# ---------- 深色电视墙配色（参考空间 IPTV频道管理） ----------
BG = "#0e1420"          # 主背景
BG_PANEL = "#16202f"    # 卡片/面板
BG_CARD = "#1b2839"     # 列表行底
BG_HEAD = "#101a29"     # 顶栏/表头
BORDER = "#26374d"
TEXT = "#e8eef6"
MUTED = "#8fa3ba"
ACCENT = "#2f80ed"
ACCENT_DARK = "#1b5fd0"
SEL_BG = "#1d3a5f"
OK_FG = "#2ecc8f"
FAIL_FG = "#ff6b6b"
TESTING_FG = "#5aa9ff"
FONT = "Microsoft YaHei UI"


# ---------------- m3u 解析 ----------------
def parse_extinf(line):
    info = {"name": "", "tvg_id": "", "tvg_name": "",
            "tvg_logo": "", "group": ""}
    for m in re.finditer(r'([A-Za-z][\w-]*)="([^"]*)"', line):
        key, val = m.group(1).lower(), m.group(2)
        if key == "tvg-id":
            info["tvg_id"] = val
        elif key == "tvg-logo":
            info["tvg_logo"] = val
        elif key == "group-title":
            info["group"] = val
        elif key == "tvg-name":
            info["tvg_name"] = val
    idx = line.rfind(",")
    if idx != -1 and line[idx + 1:].strip():
        info["name"] = line[idx + 1:].strip()
    if not info["name"]:
        info["name"] = info["tvg_name"]
    return info


def parse_m3u_text(text):
    items, cur = [], None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            cur = parse_extinf(line)
        elif line.startswith("#"):
            continue
        else:
            info = cur or {"name": "", "tvg_id": "", "tvg_name": "",
                           "tvg_logo": "", "group": ""}
            info["url"] = line
            if not info["name"]:
                info["name"] = line
            info.update(status="pending", info="", format="",
                        resp_ms="", details={})
            items.append(info)
            cur = None
    seen, uniq = set(), []
    for it in items:
        if it["url"] not in seen:
            seen.add(it["url"])
            uniq.append(it)
    return uniq


def parse_m3u_file(path):
    with open(path, "rb") as f:
        raw = f.read()
    return parse_m3u_text(decode_bytes(raw))


def decode_bytes(raw):
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


def fetch_m3u_url(url, timeout=20):
    """拉取在线 m3u，返回 items。"""
    if not HAS_REQUESTS:
        raise RuntimeError("缺少 requests 库：pip install requests")
    r = requests.get(url, timeout=timeout, headers={"User-Agent": UA})
    r.raise_for_status()
    return parse_m3u_text(decode_bytes(r.content))


def esc_attr(s):
    return (s or "").replace("&", "&amp;").replace('"', "&quot;")


def build_extinf(it):
    parts = ["#EXTINF:-1"]
    if it.get("tvg_id"):
        parts.append(f' tvg-id="{esc_attr(it["tvg_id"])}"')
    parts.append(f' tvg-name="{esc_attr(it.get("tvg_name") or it.get("name", ""))}"')
    if it.get("tvg_logo"):
        parts.append(f' tvg-logo="{esc_attr(it["tvg_logo"])}"')
    if it.get("group"):
        parts.append(f' group-title="{esc_attr(it["group"])}"')
    parts.append(f',{it.get("name", "")}')
    return "".join(parts)


def export_m3u_text(items, blank_between=True):
    """gatv 格式：EXTINF 单行、地址下一行、频道间空行（可选）。"""
    out = ["#EXTM3U", ""]
    for it in items:
        out.append(build_extinf(it))
        out.append(it["url"])
        if blank_between:
            out.append("")
    return "\n".join(out).rstrip() + "\n"


# ---------------- 检测核心（沿用 m3u-checker） ----------------
def _err_info(e):
    ename = type(e).__name__
    if "ConnectTimeout" in ename or "Connect" in ename:
        return "连接超时"
    if "ReadTimeout" in ename:
        return "读取超时"
    if "ConnectionError" in ename:
        return "连接失败"
    return str(e)[:40]


def _fetch_body(session, url, timeout, max_bytes=65536):
    t0 = time.time()
    try:
        r = session.get(url, timeout=timeout, stream=True,
                        headers={"User-Agent": UA}, allow_redirects=True)
        if r.status_code != 200:
            r.close()
            return False, b"", "", f"HTTP {r.status_code}", int((time.time() - t0) * 1000)
        ctype = (r.headers.get("Content-Type") or "").lower()
        buf, total = [], 0
        for chunk in r.iter_content(8192):
            if chunk:
                buf.append(chunk)
                total += len(chunk)
                if total >= max_bytes:
                    break
        r.close()
        data = b"".join(buf)
        ms = int((time.time() - t0) * 1000)
        if not data:
            return False, b"", ctype, "空响应", ms
        if "text/html" in ctype or data.lstrip()[:1] == b"<":
            return False, b"", ctype, "返回网页非流媒体", ms
        return True, data, ctype, "", ms
    except Exception as e:
        return False, b"", "", _err_info(e), int((time.time() - t0) * 1000)


def _parse_m3u8(text, base_url):
    lines = [ln.strip() for ln in text.splitlines()]
    meta = {"is_master": False, "uris": [], "target_duration": "",
            "bandwidth": "", "codecs": ""}
    for ln in lines:
        if "#EXT-X-STREAM-INF" in ln:
            meta["is_master"] = True
            m = re.search(r"BANDWIDTH=(\d+)", ln)
            if m:
                bw = int(m.group(1))
                meta["bandwidth"] = f"{bw // 1000} kbps" if bw >= 1000 else f"{bw} bps"
            m = re.search(r'CODECS="([^"]+)"', ln)
            if m:
                meta["codecs"] = m.group(1)
        m = re.match(r"#EXT-X-TARGETDURATION:(\d+)", ln)
        if m:
            meta["target_duration"] = m.group(1) + "s"
    meta["uris"] = [urljoin(base_url, ln) for ln in lines
                    if ln and not ln.startswith("#")]
    return meta


def _sniff_segment(data):
    if not data:
        return None
    if data[0] == 0x47:
        return "TS"
    if b"ftyp" in data[:32]:
        return "fMP4"
    return None


def _new_details():
    return {"stream_type": "", "playlist_ms": 0, "variant_ms": 0,
            "segment_ms": 0, "total_ms": 0, "segments": 0,
            "target_duration": "", "bandwidth": "", "codecs": "",
            "variant_url": "", "segment_url": "", "segment_format": ""}


def _verify_m3u8(session, url, text, timeout, details, depth=0):
    if depth > 2:
        return False, "嵌套过深"
    meta = _parse_m3u8(text, url)
    if not meta["uris"]:
        return False, "空播放列表"
    details["segments"] = len(meta["uris"])
    details["target_duration"] = meta["target_duration"]
    if meta["is_master"]:
        details["stream_type"] = "m3u8主播放列表"
        details["bandwidth"] = meta["bandwidth"]
        details["codecs"] = meta["codecs"]
        first = meta["uris"][0]
        details["variant_url"] = first
        ok, data, _, err, ms = _fetch_body(session, first, timeout)
        details["variant_ms"] = ms
        if not ok:
            return False, f"子码流失效({err})"
        t2 = data.decode("utf-8", errors="ignore")
        if not t2.lstrip().upper().startswith("#EXTM3U"):
            return False, "子码流非播放列表"
        return _verify_m3u8(session, first, t2, timeout, details, depth + 1)
    details["stream_type"] = "m3u8媒体列表"
    for seg_url in meta["uris"][:2]:
        ok, data, _, err, ms = _fetch_body(session, seg_url, timeout,
                                           max_bytes=16384)
        details["segment_ms"] += ms
        details["segment_url"] = seg_url
        if not ok:
            return False, f"分片失效({err})"
        fmt = _sniff_segment(data)
        if not fmt:
            return False, "分片非媒体数据"
        details["segment_format"] = fmt
    return True, ""


def check_url(session, url, timeout):
    t0 = time.time()
    details = _new_details()
    ok, data, ctype, err, ms = _fetch_body(session, url, timeout)
    details["playlist_ms"] = ms
    if not ok:
        details["total_ms"] = int((time.time() - t0) * 1000)
        return False, f"{err}·{details['total_ms']/1000:.1f}s", details
    text = data.decode("utf-8", errors="ignore")
    if text.lstrip().upper().startswith("#EXTM3U"):
        ok2, reason = _verify_m3u8(session, url, text, timeout, details)
        details["total_ms"] = int((time.time() - t0) * 1000)
        ts = f"{details['total_ms']/1000:.1f}s"
        if ok2:
            return True, f"有效·{details['segment_format'] or 'm3u8'}·{ts}", details
        return False, f"{reason}·{ts}", details
    fmt = _sniff_segment(data)
    details["total_ms"] = int((time.time() - t0) * 1000)
    ts = f"{details['total_ms']/1000:.1f}s"
    if fmt:
        details["stream_type"] = fmt
        details["segment_format"] = fmt
        return True, f"有效·{fmt}·{ts}", details
    for t in MEDIA_CT:
        if t in ctype:
            details["stream_type"] = t
            return True, f"有效·{t}·{ts}", details
    details["stream_type"] = ctype.split(";")[0].strip() or "未知"
    return True, f"有效·{details['stream_type']}·{ts}", details


# ---------------- 频道库（本地文件） ----------------
def ensure_library():
    """首次运行生成种子库：优先用随包 data/channels.json，
    缺失时从 logo 目录扫描生成空分组库，保证程序可启动。"""
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(os.path.join(LOGO_DIR, "land"), exist_ok=True)
    os.makedirs(os.path.join(LOGO_DIR, "out"), exist_ok=True)
    if os.path.exists(LIB_PATH):
        return load_library()
    channels = []
    for region, group in (("land", "国内频道"), ("out", "港澳台频道")):
        d = os.path.join(LOGO_DIR, region)
        for fn in sorted(os.listdir(d)):
            if fn.lower().endswith((".png", ".jpg", ".webp")):
                channels.append({"name": os.path.splitext(fn)[0],
                                 "group": group, "aliases": [],
                                 "logo": f"logo/{region}/{fn}",
                                 "tvg_id": "", "region": region})
    lib = {"version": 1, "channels": channels}
    save_library(lib)
    return lib


def load_library(path=LIB_PATH):
    with open(path, encoding="utf-8-sig") as f:
        lib = json.load(f)
    if isinstance(lib, list):
        lib = {"version": 1, "channels": lib}
    lib.setdefault("channels", [])
    return lib


def save_library(lib, path=LIB_PATH):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(lib, f, ensure_ascii=False, indent=2)


def logo_local_path(logo):
    """logo 字段（本地相对路径或 clashrule 远程 URL）→ 本地文件路径。"""
    if not logo:
        return ""
    if "/logo/land/" in logo or "/logo/out/" in logo:
        region = "land" if "/logo/land/" in logo else "out"
        fn = unquote(logo.rsplit("/", 1)[1].split("?")[0])
        return os.path.join(LOGO_DIR, region, fn)
    if logo.startswith(("http://", "https://")):
        return ""
    return os.path.join(BASE_DIR, logo.replace("/", os.sep))


def find_potplayer():
    for p in (r"C:\Program Files\DAUM\PotPlayer\PotPlayerMini64.exe",
              r"C:\Program Files\DAUM\PotPlayer\PotPlayer64.exe",
              r"C:\Program Files\DAUM\PotPlayer\PotPlayerMini.exe",
              r"C:\Program Files\DAUM\PotPlayer\PotPlayer.exe",
              r"C:\Program Files (x86)\DAUM\PotPlayer\PotPlayerMini.exe",
              r"C:\Program Files (x86)\DAUM\PotPlayer\PotPlayer.exe"):
        if os.path.exists(p):
            return p
    for name in ("PotPlayerMini64.exe", "PotPlayer64.exe",
                 "PotPlayerMini.exe", "PotPlayer.exe"):
        f = shutil.which(name)
        if f:
            return f
    return ""


# ---------------- 界面 ----------------
class App:
    def __init__(self, root):
        self.root = root
        root.title(APP_NAME)
        root.geometry("1320x840")
        root.minsize(1080, 640)
        root.configure(bg=BG)
        self.items = []
        self.testing = False
        self.stop_event = threading.Event()
        self.result_q = queue.Queue()
        self.test_start = 0
        self.workers_var = tk.IntVar(value=16)
        self.timeout_var = tk.IntVar(value=10)
        self.potplayer_path = find_potplayer()
        self._logo_cache = {}
        self.library = ensure_library()
        self._build_style()
        self._build_ui()
        self.refresh_play()
        self.refresh_lib()
        root.after(120, self._poll_results)
        if not HAS_REQUESTS:
            messagebox.showerror("缺少依赖",
                                 "需要 requests 库，请执行:\n\npip install requests")

    # ---------- 样式/控件 ----------
    def _build_style(self):
        s = ttk.Style()
        try:
            s.theme_use("clam")
        except Exception:
            pass
        s.configure("Dark.Treeview", background=BG_CARD,
                    fieldbackground=BG_CARD, foreground=TEXT,
                    rowheight=34, font=(FONT, 10), borderwidth=0,
                    relief="flat")
        s.configure("Dark.Treeview.Heading", background=BG_HEAD,
                    foreground=MUTED, font=(FONT, 10, "bold"),
                    relief="flat", borderwidth=0)
        s.map("Dark.Treeview", background=[("selected", SEL_BG)],
              foreground=[("selected", TEXT)])
        s.configure("Dark.Horizontal.TProgressbar", background=ACCENT,
                    troughcolor=BG_PANEL, borderwidth=0, thickness=6)
        s.configure("Dark.TNotebook", background=BG, borderwidth=0)
        s.configure("Dark.TNotebook.Tab", background=BG_PANEL,
                    foreground=MUTED, font=(FONT, 11, "bold"),
                    padding=(22, 8), borderwidth=0)
        s.map("Dark.TNotebook.Tab", background=[("selected", ACCENT)],
              foreground=[("selected", "white")])
        s.configure("Dark.TCombobox", fieldbackground=BG_CARD,
                    background=BG_PANEL, foreground=TEXT,
                    font=(FONT, 10), arrowcolor=MUTED)
        s.configure("Dark.TSpinbox", fieldbackground=BG_CARD,
                    background=BG_PANEL, foreground=TEXT, font=(FONT, 10))

    def btn(self, parent, text, command, primary=False):
        bg = ACCENT if primary else BG_CARD
        b = tk.Button(parent, text=text, command=command, bg=bg,
                      fg="white" if primary else TEXT,
                      activebackground=ACCENT_DARK if primary else SEL_BG,
                      activeforeground="white",
                      font=(FONT, 10, "bold" if primary else "normal"),
                      bd=0, relief="flat", cursor="hand2",
                      padx=14, pady=6, highlightthickness=1,
                      highlightbackground=ACCENT if primary else BORDER)
        b.bind("<Enter>", lambda e: b.config(
            bg=ACCENT_DARK if primary else SEL_BG))
        b.bind("<Leave>", lambda e: b.config(bg=bg))
        return b

    def entry(self, parent, width=30):
        return tk.Entry(parent, width=width, font=(FONT, 10), bg=BG_CARD,
                        fg=TEXT, insertbackground=TEXT, relief="flat",
                        highlightbackground=BORDER, highlightthickness=1)

    def label(self, parent, text, bold=False, muted=False, size=10):
        return tk.Label(parent, text=text, bg=parent["bg"],
                        fg=MUTED if muted else TEXT,
                        font=(FONT, size, "bold" if bold else "normal"))

    def panel(self, parent):
        f = tk.Frame(parent, bg=BG_PANEL, highlightbackground=BORDER,
                     highlightthickness=1)
        f.pack(fill="x", padx=12, pady=6)
        inner = tk.Frame(f, bg=BG_PANEL)
        inner.pack(fill="x", padx=12, pady=10)
        return inner

    def tree(self, parent, cols, widths):
        wrap = tk.Frame(parent, bg=BG_PANEL, highlightbackground=BORDER,
                        highlightthickness=1)
        wrap.pack(fill="both", expand=True, padx=12, pady=6)
        tv = ttk.Treeview(wrap, columns=[c[0] for c in cols],
                          show="tree headings", style="Dark.Treeview")
        tv.column("#0", width=64, anchor="center", stretch=False)
        tv.heading("#0", text="台标")
        for key, title in cols:
            tv.heading(key, text=title)
            tv.column(key, width=widths[key],
                      anchor="center" if key in
                      ("status", "format", "resp", "count", "region")
                      else "w")
        vsb = tk.Scrollbar(wrap, orient="vertical", command=tv.yview,
                           bg=BG_PANEL, troughcolor=BG, bd=0,
                           relief="flat", width=12, highlightthickness=0,
                           activebackground=SEL_BG)
        tv.configure(yscrollcommand=vsb.set)
        tv.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        vsb.pack(side="right", fill="y", padx=(0, 6), pady=8)
        return tv

    def logo_image(self, logo, name=""):
        """本地台标缩略图；缺图/Pillow 缺失返回 None（首字占位在名称列）。"""
        path = logo_local_path(logo)
        if not path or not os.path.exists(path) or not HAS_PIL:
            return None
        if path in self._logo_cache:
            return self._logo_cache[path]
        try:
            im = Image.open(path).convert("RGBA")
            im.thumbnail((56, 30))
            bg = Image.new("RGBA", (56, 30), (27, 40, 57, 255))
            bg.alpha_composite(im, ((56 - im.width) // 2,
                                    (30 - im.height) // 2))
            photo = ImageTk.PhotoImage(bg)
        except Exception:
            photo = None
        self._logo_cache[path] = photo
        return photo

    # ---------- 布局 ----------
    def _build_ui(self):
        header = tk.Frame(self.root, bg=BG_HEAD, height=58,
                          highlightbackground=BORDER, highlightthickness=1)
        header.pack(fill="x")
        header.pack_propagate(False)
        tk.Label(header, text="📺 IPTV管理", bg=BG_HEAD, fg=TEXT,
                 font=(FONT, 15, "bold")).pack(side="left", padx=16, pady=12)
        self.stats_lbl = tk.Label(header, text="", bg=BG_HEAD, fg=MUTED,
                                  font=(FONT, 10))
        self.stats_lbl.pack(side="left", padx=8, pady=16)
        pot = "PotPlayer: 已找到" if self.potplayer_path else "PotPlayer: 未找到"
        self.pot_lbl = tk.Label(header, text=pot, bg=BG_HEAD,
                                fg=OK_FG if self.potplayer_path else MUTED,
                                font=(FONT, 9))
        self.pot_lbl.pack(side="right", padx=8, pady=16)
        tk.Button(header, text="设置路径", command=self.set_potplayer,
                  bg=BG_HEAD, fg=ACCENT, bd=0, cursor="hand2",
                  font=(FONT, 9, "underline")).pack(side="right", pady=16)

        nb = ttk.Notebook(self.root, style="Dark.TNotebook")
        nb.pack(fill="both", expand=True, padx=6, pady=6)
        self.tab_play = tk.Frame(nb, bg=BG)
        self.tab_lib = tk.Frame(nb, bg=BG)
        nb.add(self.tab_play, text="播放频道")
        nb.add(self.tab_lib, text="频道库")
        self._build_play_tab()
        self._build_lib_tab()

    def _build_play_tab(self):
        bar = self.panel(self.tab_play)
        self.btn(bar, "📂 导入本地m3u", self.import_local).pack(side="left", padx=4)
        self.url_entry = self.entry(bar, width=42)
        self.url_entry.pack(side="left", padx=(10, 4), ipady=5)
        self.url_entry.insert(0, "https://")
        self.btn(bar, "🌐 导入在线m3u", self.import_online).pack(side="left", padx=4)
        self.btn(bar, "💾 导出m3u", self.export_m3u).pack(side="left", padx=4)
        self.start_btn = self.btn(bar, "▶ 开始测试", self.start_test, True)
        self.start_btn.pack(side="left", padx=4)
        self.stop_btn = self.btn(bar, "⏹ 停止", self.stop_test)
        self.stop_btn.pack(side="left", padx=4)
        self.btn(bar, "▶ 播放选中", self.play_selected).pack(side="left", padx=4)
        self.label(bar, "并发", muted=True).pack(side="left", padx=(12, 2))
        ttk.Spinbox(bar, from_=1, to=64, width=5, textvariable=self.workers_var,
                    style="Dark.TSpinbox").pack(side="left")
        self.label(bar, "超时秒", muted=True).pack(side="left", padx=(8, 2))
        ttk.Spinbox(bar, from_=3, to=60, width=5, textvariable=self.timeout_var,
                    style="Dark.TSpinbox").pack(side="left")

        filt = self.panel(self.tab_play)
        self.label(filt, "搜索", bold=True).pack(side="left")
        self.play_search = self.entry(filt, width=24)
        self.play_search.pack(side="left", padx=6, ipady=4)
        self.play_search.bind("<KeyRelease>", lambda e: self.refresh_play())
        self.label(filt, "分组", bold=True).pack(side="left", padx=(10, 4))
        self.play_group = ttk.Combobox(filt, width=18, state="readonly",
                                       style="Dark.TCombobox")
        self.play_group.pack(side="left")
        self.play_group.bind("<<ComboboxSelected>>",
                             lambda e: self.refresh_play())
        self.label(filt, "状态", bold=True).pack(side="left", padx=(10, 4))
        self.play_status = ttk.Combobox(
            filt, width=10, state="readonly", style="Dark.TCombobox",
            values=["全部", "有效", "失效", "未测试"])
        self.play_status.set("全部")
        self.play_status.pack(side="left")
        self.play_status.bind("<<ComboboxSelected>>",
                              lambda e: self.refresh_play())
        self.btn(filt, "🗑 删除失效项", self.delete_failed).pack(side="left", padx=10)
        self.btn(filt, "✖ 删除选中", self.delete_selected).pack(side="left", padx=4)
        self.btn(filt, "清空", self.clear_all).pack(side="left", padx=4)
        self.label(filt, "双击详情可编辑", muted=True, size=9).pack(side="left", padx=8)

        cols = [("name", "频道名称"), ("group", "分组"),
                ("status", "状态"), ("format", "格式"),
                ("resp", "响应(ms)"), ("url", "播放地址")]
        self.play_tree = self.tree(self.tab_play, cols,
                                   {"name": 190, "group": 130, "status": 80,
                                    "format": 100, "resp": 90, "url": 420})
        for st, fg in (("ok", OK_FG), ("fail", FAIL_FG),
                       ("testing", TESTING_FG), ("pending", MUTED)):
            self.play_tree.tag_configure(st, foreground=fg)
        self.play_tree.bind("<Double-1>", self.show_detail)

        p = self.panel(self.tab_play)
        self.progress = ttk.Progressbar(p, mode="determinate",
                                        style="Dark.Horizontal.TProgressbar")
        self.progress.pack(fill="x", pady=(0, 6))
        self.status_lbl = self.label(p, "导入本地或在线 m3u 开始")
        self.status_lbl.pack(anchor="w")

    def _build_lib_tab(self):
        bar = self.panel(self.tab_lib)
        self.btn(bar, "＋ 新增频道", lambda: self.edit_lib_channel(None),
                 True).pack(side="left", padx=4)
        self.btn(bar, "✎ 编辑选中", self.edit_lib_selected).pack(side="left", padx=4)
        self.btn(bar, "✖ 删除选中", self.delete_lib_selected).pack(side="left", padx=4)
        self.btn(bar, "📥 导入频道库", self.import_library).pack(side="left", padx=4)
        self.btn(bar, "📤 导出JSON", lambda: self.export_library("json")).pack(side="left", padx=4)
        self.btn(bar, "📤 导出TXT", lambda: self.export_library("txt")).pack(side="left", padx=4)
        self.label(bar, "库文件 data/channels.json · 图标 logo/land+out",
                   muted=True, size=9).pack(side="left", padx=10)

        filt = self.panel(self.tab_lib)
        self.label(filt, "搜索", bold=True).pack(side="left")
        self.lib_search = self.entry(filt, width=26)
        self.lib_search.pack(side="left", padx=6, ipady=4)
        self.lib_search.bind("<KeyRelease>", lambda e: self.refresh_lib())
        self.label(filt, "分组", bold=True).pack(side="left", padx=(10, 4))
        self.lib_group = ttk.Combobox(filt, width=18, state="readonly",
                                      style="Dark.TCombobox")
        self.lib_group.pack(side="left")
        self.lib_group.bind("<<ComboboxSelected>>",
                            lambda e: self.refresh_lib())
        self.lib_stats = self.label(filt, "", muted=True)
        self.lib_stats.pack(side="left", padx=12)

        cols = [("name", "频道名称"), ("group", "分组"),
                ("region", "区域"), ("count", "别名数"),
                ("aliases", "别名"), ("logo", "台标(本地)")]
        self.lib_tree = self.tree(self.tab_lib, cols,
                                  {"name": 200, "group": 130, "region": 70,
                                   "count": 70, "aliases": 340, "logo": 260})
        self.lib_tree.bind("<Double-1>", lambda e: self.edit_lib_selected())

    # ---------- 统计 ----------
    def update_stats(self):
        total = len(self.items)
        ok = sum(1 for i in self.items if i["status"] == "ok")
        fail = sum(1 for i in self.items if i["status"] == "fail")
        self.stats_lbl.config(
            text=f"播放 {total} · 有效 {ok} · 失效 {fail} · "
                 f"频道库 {len(self.library['channels'])}")
        self.progress["maximum"] = max(total, 1)
        self.progress["value"] = ok + fail

    # ---------- 播放频道 ----------
    def set_items(self, items, source):
        self.items = items
        groups = ["全部分组"] + sorted({i.get("group") or "未分组"
                                         for i in items})
        self.play_group["values"] = groups
        self.play_group.set("全部分组")
        self.refresh_play()
        self.status_lbl.config(text=f"已从{source}导入 {len(items)} 个频道")
        self.update_stats()

    def import_local(self):
        if self.testing:
            return
        path = filedialog.askopenfilename(
            title="选择 m3u 文件",
            filetypes=[("M3U 播放列表", "*.m3u *.m3u8"), ("全部文件", "*.*")])
        if not path:
            return
        try:
            items = parse_m3u_file(path)
        except Exception as e:
            messagebox.showerror("错误", f"读取失败:\n{e}")
            return
        if not items:
            messagebox.showinfo("提示", "文件中没有解析到播放地址")
            return
        self.set_items(items, "本地文件")

    def import_online(self):
        if self.testing:
            return
        url = self.url_entry.get().strip()
        if not url.startswith(("http://", "https://")):
            messagebox.showwarning("提示", "请输入在线 m3u 地址（http/https）")
            return
        self.status_lbl.config(text=f"正在拉取 {url} …")

        def work():
            try:
                items = fetch_m3u_url(url)
                self.root.after(0, lambda: self.set_items(items, "在线地址")
                                if items else messagebox.showinfo(
                                    "提示", "该地址没有解析到播放地址"))
            except Exception as e:
                self.root.after(0, lambda: messagebox.showerror(
                    "拉取失败", f"{url}\n{e}"))
        threading.Thread(target=work, daemon=True).start()

    def _play_visible(self, it):
        q = self.play_search.get().strip().lower()
        if q and q not in it["name"].lower() and q not in it["url"].lower():
            return False
        g = self.play_group.get()
        if g and g != "全部分组" and (it.get("group") or "未分组") != g:
            return False
        st = self.play_status.get()
        if st != "全部" and STATUS_TEXT[it["status"]] != st:
            return False
        return True

    def refresh_play(self):
        if not hasattr(self, "play_tree"):
            return
        self.play_tree.delete(*self.play_tree.get_children())
        for i, it in enumerate(self.items):
            if not self._play_visible(it):
                continue
            img = self.logo_image(it.get("tvg_logo", ""), it["name"])
            self.play_tree.insert(
                "", "end", iid=str(i), image=img or "",
                text="" if img else (it["name"][:1] or "?"),
                tags=(it["status"],),
                values=(it["name"], it.get("group", ""),
                        STATUS_TEXT[it["status"]], it.get("format", ""),
                        it.get("resp_ms", ""), it["url"]))
        self.update_stats()

    def _update_row(self, i):
        if self.play_tree.exists(str(i)):
            it = self.items[i]
            self.play_tree.item(str(i), tags=(it["status"],),
                                values=(it["name"], it.get("group", ""),
                                        STATUS_TEXT[it["status"]],
                                        it.get("format", ""),
                                        it.get("resp_ms", ""), it["url"]))

    # ---------- 测试 ----------
    def start_test(self):
        if self.testing or not self.items or not HAS_REQUESTS:
            return
        self.testing = True
        self.stop_event.clear()
        self.test_start = time.time()
        for it in self.items:
            if it["status"] in ("pending", "fail"):
                it.update(status="testing", info="", format="", resp_ms="")
        self.refresh_play()
        threading.Thread(target=self._test_thread, daemon=True).start()

    def _test_thread(self):
        workers = max(1, min(64, self.workers_var.get()))
        timeout = max(3, min(60, self.timeout_var.get()))
        session = requests.Session()
        targets = [i for i, it in enumerate(self.items)
                   if it["status"] == "testing"]
        try:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {}
                for i in targets:
                    if self.stop_event.is_set():
                        break
                    futures[pool.submit(check_url, session,
                                        self.items[i]["url"], timeout)] = i
                for fut in as_completed(futures):
                    if self.stop_event.is_set():
                        continue
                    try:
                        ok, short, details = fut.result()
                    except Exception as e:
                        ok, short, details = False, str(e)[:40], {}
                    self.result_q.put((futures[fut], ok, short, details))
        finally:
            self.result_q.put(("__done__", None, None, None))

    def _poll_results(self):
        try:
            while True:
                msg = self.result_q.get_nowait()
                if msg[0] == "__done__":
                    self._finish_test()
                    continue
                i, ok, short, details = msg
                if i >= len(self.items):
                    continue
                it = self.items[i]
                it["status"] = "ok" if ok else "fail"
                it["info"] = short
                it["details"] = details or {}
                d = it["details"]
                fmt = (d.get("segment_format") or d.get("stream_type") or "")
                it["format"] = fmt[:24]
                it["resp_ms"] = str(d.get("total_ms", "")) if d.get("total_ms") else ""
                if not it["format"] and not ok and short:
                    it["format"] = short.split("·")[0][:12]
                self._update_row(i)
                self.update_stats()
                done = sum(1 for x in self.items
                           if x["status"] in ("ok", "fail"))
                self.status_lbl.config(
                    text=f"进度 {done}/{len(self.items)} · "
                         f"用时 {time.time() - self.test_start:.0f}s")
        except queue.Empty:
            pass
        self.root.after(120, self._poll_results)

    def _finish_test(self):
        for it in self.items:
            if it["status"] == "testing":
                it.update(status="pending", info="", format="", resp_ms="")
        self.testing = False
        self.refresh_play()
        ok = sum(1 for i in self.items if i["status"] == "ok")
        fail = sum(1 for i in self.items if i["status"] == "fail")
        self.status_lbl.config(text=f"测试完成 · 有效 {ok} · 失效 {fail}")

    def stop_test(self):
        if self.testing:
            self.stop_event.set()
            self.status_lbl.config(text="正在停止…")

    # ---------- 播放/删除/导出 ----------
    def set_potplayer(self):
        p = filedialog.askopenfilename(title="选择 PotPlayer 执行文件",
                                       filetypes=[("PotPlayer", "*.exe"),
                                                  ("全部文件", "*.*")])
        if p:
            self.potplayer_path = p
            self.pot_lbl.config(text="PotPlayer: 已找到", fg=OK_FG)

    def play_selected(self):
        sel = self.play_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选择一个频道")
            return
        it = self.items[int(sel[0])]
        self._play(it["url"], it.get("name", ""))

    def _play(self, url, name=""):
        path = self.potplayer_path
        if not path or not os.path.exists(path):
            path = find_potplayer()
            self.potplayer_path = path
        if not path or not os.path.exists(path):
            if messagebox.askyesno("未找到 PotPlayer",
                                   "是否手动选择 PotPlayer 执行文件？"):
                p = filedialog.askopenfilename(
                    title="选择 PotPlayer", filetypes=[("PotPlayer", "*.exe")])
                if not p:
                    return
                self.potplayer_path = path = p
                self.pot_lbl.config(text="PotPlayer: 已找到", fg=OK_FG)
            else:
                return
        try:
            subprocess.Popen([path, url])
            self.status_lbl.config(text=f"已调用 PotPlayer 播放：{name or url[:60]}")
        except Exception as e:
            messagebox.showerror("播放失败", f"调用 PotPlayer 失败:\n{e}")

    def delete_selected(self):
        if self.testing:
            return
        sel = self.play_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选择要删除的频道")
            return
        idxs = sorted((int(s) for s in sel), reverse=True)
        if messagebox.askyesno("确认", f"删除选中的 {len(idxs)} 个频道?"):
            for i in idxs:
                if 0 <= i < len(self.items):
                    del self.items[i]
            self.refresh_play()

    def delete_failed(self):
        fails = [i for i in self.items if i["status"] == "fail"]
        if fails and messagebox.askyesno("确认", f"删除 {len(fails)} 个失效频道?"):
            self.items = [i for i in self.items if i["status"] != "fail"]
            self.refresh_play()

    def clear_all(self):
        if not self.testing and self.items and \
                messagebox.askyesno("确认", "清空播放列表?"):
            self.items = []
            self.refresh_play()
            self.status_lbl.config(text="导入本地或在线 m3u 开始")

    def export_m3u(self):
        visible = [self.items[int(c)] for c in self.play_tree.get_children()
                   if int(c) < len(self.items)]
        items = visible or list(self.items)
        if not items:
            messagebox.showinfo("提示", "列表为空，没有可导出的频道")
            return
        path = filedialog.asksaveasfilename(
            title="导出当前列表为 m3u", defaultextension=".m3u",
            initialfile="gatv.m3u", filetypes=[("M3U 播放列表", "*.m3u")])
        if not path:
            return
        with open(path, "w", encoding="utf-8") as f:
            f.write(export_m3u_text(items, blank_between=True))
        messagebox.showinfo("完成", f"已导出 {len(items)} 个频道到:\n{path}")

    # ---------- 详情编辑 ----------
    def show_detail(self, event=None):
        sel = self.play_tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        it = self.items[idx]
        dlg = tk.Toplevel(self.root)
        dlg.title(f"频道详情 - {it['name']}")
        dlg.geometry("760x640")
        dlg.configure(bg=BG)
        dlg.transient(self.root)
        dlg.grab_set()
        img = self.logo_image(it.get("tvg_logo", ""), it["name"])
        head = tk.Frame(dlg, bg=BG_PANEL, highlightbackground=BORDER,
                        highlightthickness=1)
        head.pack(fill="x", padx=14, pady=10)
        lbl = tk.Label(head, image=img or "",
                       text="" if img else (it["name"][:1] or "?"),
                       bg=BG_PANEL, fg=TEXT, font=(FONT, 20, "bold"))
        lbl.image = img
        lbl.pack(side="left", padx=14, pady=10)
        tk.Label(head, text=it["name"], bg=BG_PANEL, fg=TEXT,
                 font=(FONT, 14, "bold")).pack(side="left", pady=10)

        form = tk.Frame(dlg, bg=BG_PANEL, highlightbackground=BORDER,
                        highlightthickness=1)
        form.pack(fill="x", padx=14, pady=6)
        inner = tk.Frame(form, bg=BG_PANEL)
        inner.pack(fill="x", padx=14, pady=12)
        entries = {}
        rows = [("name", "频道名称"), ("tvg_id", "tvg-id"),
                ("tvg_name", "tvg-name"), ("tvg_logo", "台标"),
                ("group", "分组"), ("url", "播放地址")]
        for r, (key, label) in enumerate(rows):
            tk.Label(inner, text=label, width=12, bg=BG_PANEL, fg=MUTED,
                     font=(FONT, 10)).grid(row=r, column=0, sticky="w", pady=5)
            ent = self.entry(inner, width=64)
            ent.insert(0, it.get(key, ""))
            ent.grid(row=r, column=1, sticky="we", pady=5, padx=6, ipady=4)
            entries[key] = ent
        inner.columnconfigure(1, weight=1)

        d = it.get("details") or {}
        info = " · ".join(x for x in [
            STATUS_TEXT.get(it["status"], ""), d.get("stream_type", ""),
            it.get("format", ""),
            f"{it['resp_ms']}ms" if it.get("resp_ms") else "",
            d.get("bandwidth", ""), d.get("codecs", "")] if x)
        tk.Label(dlg, text=f"流媒体信息：{info or '尚未检测'}", bg=BG,
                 fg=MUTED, font=(FONT, 10), wraplength=700,
                 justify="left").pack(anchor="w", padx=16, pady=8)

        def save():
            for key, _ in rows:
                it[key] = entries[key].get().strip()
            if not it["url"]:
                messagebox.showwarning("提示", "播放地址不能为空", parent=dlg)
                return
            self.refresh_play()
            messagebox.showinfo("已保存", "频道信息已更新", parent=dlg)

        bot = tk.Frame(dlg, bg=BG)
        bot.pack(fill="x", padx=14, pady=12)
        self.btn(bot, "💾 保存修改", save, True).pack(side="left", padx=4)
        self.btn(bot, "▶ PotPlayer 播放",
                 lambda: self._play(it["url"], it["name"])).pack(side="left", padx=4)
        self.btn(bot, "关闭", dlg.destroy).pack(side="right", padx=4)

    # ---------- 频道库 ----------
    def refresh_lib(self):
        if not hasattr(self, "lib_tree"):
            return
        channels = self.library["channels"]
        groups = ["全部分组"] + sorted({c.get("group") or "未分组"
                                         for c in channels})
        cur = self.lib_group.get()
        self.lib_group["values"] = groups
        if cur not in groups:
            self.lib_group.set("全部分组")
            cur = "全部分组"
        q = self.lib_search.get().strip().lower()
        self.lib_tree.delete(*self.lib_tree.get_children())
        shown = 0
        for i, c in enumerate(channels):
            if cur != "全部分组" and (c.get("group") or "未分组") != cur:
                continue
            if q and q not in c["name"].lower() and not any(
                    q in a.lower() for a in c.get("aliases", [])):
                continue
            img = self.logo_image(c.get("logo", ""), c["name"])
            self.lib_tree.insert(
                "", "end", iid=str(i), image=img or "",
                text="" if img else (c["name"][:1] or "?"),
                values=(c["name"], c.get("group", ""),
                        "国内" if c.get("region") == "land" else "非国内",
                        len(c.get("aliases", [])),
                        "、".join(c.get("aliases", [])[:8]),
                        c.get("logo", "")))
            shown += 1
        with_logo = sum(1 for c in channels if c.get("logo"))
        self.lib_stats.config(
            text=f"共 {len(channels)} 频道 · 显示 {shown} · 有台标 {with_logo}")
        self.update_stats()

    def edit_lib_selected(self):
        sel = self.lib_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选择一个频道")
            return
        self.edit_lib_channel(int(sel[0]))

    def edit_lib_channel(self, idx):
        is_new = idx is None
        c = {"name": "", "group": "港澳台频道", "aliases": [],
             "logo": "", "tvg_id": "", "region": "out"} if is_new \
            else dict(self.library["channels"][idx])
        dlg = tk.Toplevel(self.root)
        dlg.title("新增频道" if is_new else f"编辑频道 - {c['name']}")
        dlg.geometry("680x520")
        dlg.configure(bg=BG)
        dlg.transient(self.root)
        dlg.grab_set()
        form = tk.Frame(dlg, bg=BG_PANEL, highlightbackground=BORDER,
                        highlightthickness=1)
        form.pack(fill="both", expand=True, padx=14, pady=12)
        inner = tk.Frame(form, bg=BG_PANEL)
        inner.pack(fill="x", padx=14, pady=12)
        entries = {}
        rows = [("name", "频道名称", c.get("name", "")),
                ("group", "分组", c.get("group", "")),
                ("tvg_id", "tvg-id", c.get("tvg_id", "")),
                ("logo", "台标(本地)", c.get("logo", "")),
                ("aliases", "别名(逗号分隔)",
                 ",".join(c.get("aliases", [])))]
        for r, (key, label, value) in enumerate(rows):
            tk.Label(inner, text=label, width=16, bg=BG_PANEL, fg=MUTED,
                     font=(FONT, 10)).grid(row=r, column=0, sticky="w", pady=6)
            ent = self.entry(inner, width=52)
            ent.insert(0, value)
            ent.grid(row=r, column=1, sticky="we", pady=6, padx=6, ipady=4)
            entries[key] = ent
        inner.columnconfigure(1, weight=1)
        tk.Label(inner, text="区域", width=16, bg=BG_PANEL, fg=MUTED,
                 font=(FONT, 10)).grid(row=len(rows), column=0,
                                       sticky="w", pady=6)
        region_var = tk.StringVar(
            value="国内(land)" if c.get("region") == "land" else "非国内(out)")
        ttk.Combobox(inner, textvariable=region_var, state="readonly",
                     values=["国内(land)", "非国内(out)"],
                     style="Dark.TCombobox").grid(
                         row=len(rows), column=1, sticky="w", padx=6)

        def pick_logo():
            p = filedialog.askopenfilename(
                title="选择台标图片", initialdir=LOGO_DIR,
                filetypes=[("图片", "*.png *.jpg *.webp"), ("全部文件", "*.*")],
                parent=dlg)
            if p:
                try:
                    rel = os.path.relpath(p, BASE_DIR).replace(os.sep, "/")
                except Exception:
                    rel = p
                entries["logo"].delete(0, "end")
                entries["logo"].insert(0, rel)
        self.btn(inner, "选择台标文件…", pick_logo).grid(
            row=len(rows) + 1, column=1, sticky="w", padx=6, pady=6)

        def save():
            name = entries["name"].get().strip()
            if not name:
                messagebox.showwarning("提示", "频道名称不能为空", parent=dlg)
                return
            c.update(name=name,
                     group=entries["group"].get().strip() or "未分组",
                     tvg_id=entries["tvg_id"].get().strip(),
                     logo=entries["logo"].get().strip(),
                     aliases=[a.strip() for a in
                              entries["aliases"].get().replace("，", ",").split(",")
                              if a.strip()],
                     region="land" if region_var.get().startswith("国内")
                     else "out")
            if is_new:
                self.library["channels"].append(c)
            else:
                self.library["channels"][idx] = c
            save_library(self.library)
            self.refresh_lib()
            dlg.destroy()
        bot = tk.Frame(dlg, bg=BG)
        bot.pack(fill="x", padx=14, pady=(0, 14))
        self.btn(bot, "💾 保存", save, True).pack(side="left", padx=4)
        self.btn(bot, "取消", dlg.destroy).pack(side="right", padx=4)

    def delete_lib_selected(self):
        sel = self.lib_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选择要删除的频道")
            return
        idxs = sorted((int(s) for s in sel), reverse=True)
        if messagebox.askyesno("确认", f"从频道库删除 {len(idxs)} 个频道?"):
            for i in idxs:
                if 0 <= i < len(self.library["channels"]):
                    del self.library["channels"][i]
            save_library(self.library)
            self.refresh_lib()

    def import_library(self):
        path = filedialog.askopenfilename(
            title="导入频道库 channels.json",
            filetypes=[("JSON", "*.json"), ("全部文件", "*.*")])
        if not path:
            return
        try:
            lib = load_library(path)
        except Exception as e:
            messagebox.showerror("错误", f"读取失败:\n{e}")
            return
        if not messagebox.askyesno(
                "确认", f"导入 {len(lib['channels'])} 个频道，覆盖当前频道库?"):
            return
        self.library = lib
        save_library(self.library)
        self.refresh_lib()

    def export_library(self, fmt):
        channels = self.library["channels"]
        if fmt == "json":
            path = filedialog.asksaveasfilename(
                title="导出频道库 JSON", defaultextension=".json",
                initialfile="channels.json", filetypes=[("JSON", "*.json")])
            if path:
                save_library(self.library, path)
        else:
            path = filedialog.asksaveasfilename(
                title="导出频道库 TXT", defaultextension=".txt",
                initialfile="channels.txt", filetypes=[("TXT", "*.txt")])
            if path:
                groups = []
                for c in channels:
                    if c.get("group") not in groups:
                        groups.append(c.get("group"))
                with open(path, "w", encoding="utf-8") as f:
                    for g in groups:
                        names = [c["name"] for c in channels
                                 if c.get("group") == g]
                        f.write(f"## {g}（{len(names)}）\n")
                        f.write("\n".join(names) + "\n\n")
        if path:
            messagebox.showinfo("完成", f"已导出到:\n{path}")


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
