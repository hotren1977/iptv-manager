#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
IPTV管理 - Windows 桌面软件
================================================
由 m3u-checker 改造：深色电视墙风格（参考空间「IPTV频道管理」），
双页签「频道列表 / 频道库」。

频道列表：导入在线 m3u URL 或本地 m3u/m3u8 文件，搜索/分组筛选，
并发检测有效性（分片验证），删除失效，导出 m3u，双击详情编辑，
PotPlayer 播放。
频道库：本地文件 data/channels.json（首次运行自动生成种子库：
565 非大陆 + 129 大陆），增删改、搜索、分组筛选、导入/导出。
图标：频道库 logo 存在线图标地址（主力库 hotren1977/iptv-manager，
gh-proxy raw URL，UTF-8 中文原名，大陆 logo/land/、非大陆 logo/out/）；
本地 logo/ 只是扁平台标缓存目录（不需要 land/out 子目录，可删，
程序自动创建并按在线地址下载缓存）。

打包 EXE（Windows）:
    pip install requests Pillow pyinstaller
    pyinstaller --onefile --windowed --name IPTVManager iptv_manager.py
    （中文名也可：--name IPTV管理，个别环境对中文 exe 名兼容差，推荐英文名）
运行目录只需带 data/ 文件夹（与 exe 同级）；logo/ 为自动生成的台标缓存。
"""
import hashlib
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
from tkinter import filedialog, font as tkfont, messagebox, ttk
from urllib.parse import quote, unquote, urljoin, urlparse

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
SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")
LOGO_DIR = os.path.join(BASE_DIR, "logo")  # 本地扁平台标缓存目录（可删）
# 主力图标库在线地址前缀（UTF-8 中文原名，不编码，方便手动编辑）
LOGO_BASE_URL = ("https://gh-proxy.com/https://raw.githubusercontent.com/"
                 "hotren1977/iptv-manager/main/")


def load_settings():
    """本地设置 data/settings.json（列表列宽等）；缺失/损坏返回 {}。"""
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_settings(settings):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = SETTINGS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(settings, f, ensure_ascii=False, indent=2)
        os.replace(tmp, SETTINGS_PATH)
    except Exception:
        pass

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
STATUS_TEXT = {"pending": "未测试", "testing": "测试中…",
               "ok": "有效", "fail": "失效"}
MEDIA_CT = ("mpegurl", "mp2t", "mp4", "octet-stream",
            "video/", "audio/", "application/vnd.apple")

# ---------- 深色电视墙配色（参考空间 IPTV频道管理） ----------
BG = "#0b1220"          # 主背景
BG_PANEL = "#0e1626"    # 面板
BG_CARD = "#121c30"     # 卡片/列表行底
BG_HEAD = "#0d1524"     # 顶栏/表头
BG_INPUT = "#0f1930"    # 输入框底
BG_CHIP = "#141f36"     # 未选中 chip/按钮底
BORDER = "#1a2740"      # 深色细边框（贴近背景，不突兀）
BORDER_HOVER = "#2a3d63"
TEXT = "#e8eef7"
MUTED = "#8b9bb4"
ACCENT = "#3b82f6"
ACCENT_DARK = "#2563eb"
SEL_BG = "#1d3a5f"
BG_CARD_HOVER = "#1a2742"  # 卡片悬停整卡提亮
LOGO_BG = "#1b2947"     # 台标区底：比卡片稍亮一档深蓝灰（对齐空间截图，非白色）
LOGO_BG_HOVER = "#22345c"  # 悬停时台标区同步提亮
LOGO_BG_RGB = (27, 41, 71)
SCROLL_TRACK = "#16233d"  # 滚动条轨道：比界面背景稍亮，与背景区分
SCROLL_THUMB = ACCENT     # 滑块蓝 = 开始测试按钮蓝

# 频道库分组改名（接续大陆 01·央视~05·IPTV）；旧库启动/导入自动迁移
GROUP_RENAME = {"港澳台频道": "06·港澳",
                "亚太频道": "07·亚太",
                "国际频道": "08·国际"}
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
def migrate_logo_url(logo):
    """旧本地相对路径 logo/land|out/xxx.png → 在线图标地址；其余原样。"""
    logo = (logo or "").strip()
    if logo.startswith(("logo/land/", "logo/out/")):
        return LOGO_BASE_URL + logo
    return logo


def migrate_library_groups(lib):
    """旧分组名（港澳台频道/亚太频道/国际频道）→ 06·港澳/07·亚太/08·国际。
    返回是否有改动（调用方负责写回）。"""
    changed = False
    for c in lib.get("channels", []):
        new = GROUP_RENAME.get(c.get("group", ""))
        if new:
            c["group"] = new
            changed = True
    return changed


def ensure_library():
    """默认打开程序目录 data/channels.json；缺失时生成空种子库。
    logo/ 只是台标缓存目录，不存在自动创建（不需要 land/out 子目录）。
    旧库里 logo/land|out/ 本地相对路径自动迁移为在线地址并写回。"""
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(LOGO_DIR, exist_ok=True)
    if not os.path.exists(LIB_PATH):
        lib = {"version": 1, "channels": []}
        save_library(lib)
        return lib
    lib = load_library()
    changed = migrate_library_groups(lib)
    for c in lib["channels"]:
        new = migrate_logo_url(c.get("logo", ""))
        if new != (c.get("logo") or ""):
            c["logo"] = new
            changed = True
    if changed:
        save_library(lib)
    return lib


def load_library(path=LIB_PATH):
    with open(path, encoding="utf-8-sig") as f:
        lib = json.load(f)
    if isinstance(lib, list):
        lib = {"version": 1, "channels": lib}
    lib.setdefault("channels", [])
    lib.setdefault("group_order", [])
    for c in lib["channels"]:
        c.setdefault("aliases", [])
        c.setdefault("logo", "")
        c.setdefault("tvg_id", "")
        c.setdefault("tvg_name", c.get("name", ""))
        c.setdefault("group", "未分组")
        c.setdefault("region", "out")
    return lib


def save_library(lib, path=LIB_PATH):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(lib, f, ensure_ascii=False, indent=2)


# ---------- 台标缓存（本地 logo/ 扁平缓存，在线地址下载） ----------
_cache_index = None          # 缓存文件名 -> 来源 URL（同名冲突判定）
_cache_index_lock = threading.Lock()


def _cache_index_path():
    return os.path.join(LOGO_DIR, ".cache-index.json")


def _load_cache_index():
    global _cache_index
    if _cache_index is None:
        try:
            with open(_cache_index_path(), encoding="utf-8") as f:
                _cache_index = json.load(f)
        except Exception:
            _cache_index = {}
    return _cache_index


def logo_cache_path(url):
    """在线图标地址 → 本地缓存文件路径（logo/ 扁平目录）。
    文件名用 URL 文件名（中文原名）；不同 URL 同名冲突时加短 hash 后缀。"""
    fn = unquote(urlparse(url).path.rsplit("/", 1)[-1].split("?")[0])
    fn = re.sub(r'[\\/:*?"<>|]', "_", fn).strip() or "logo.png"
    if "." not in fn:
        fn += ".png"
    with _cache_index_lock:
        index = _load_cache_index()
        owner = index.get(fn)
        if owner and owner != url:
            stem, ext = os.path.splitext(fn)
            fn = f"{stem}-{hashlib.md5(url.encode('utf-8')).hexdigest()[:8]}{ext}"
            owner = index.get(fn)
        if owner != url:
            index[fn] = url
            try:
                os.makedirs(LOGO_DIR, exist_ok=True)
                with open(_cache_index_path(), "w", encoding="utf-8") as f:
                    json.dump(index, f, ensure_ascii=False)
            except Exception:
                pass
    return os.path.join(LOGO_DIR, fn)


def logo_legacy_path(url):
    """旧版 logo/land|out/ 本地图标位置（迁移期作缓存来源，没有也无妨）。"""
    m = re.search(r"/logo/(land|out)/([^/?#]+)", url)
    if not m:
        return ""
    return os.path.join(LOGO_DIR, m.group(1), unquote(m.group(2)))


def is_online_logo(logo):
    return (logo or "").strip().startswith(("http://", "https://"))


def logo_local_path(logo):
    """logo 字段 → 本地可显示文件路径（缓存命中/旧本地路径）；未缓存返回 ""。
    在线地址查扁平缓存（及旧 land/out 位置）；本地相对/绝对路径兼容旧数据。"""
    logo = (logo or "").strip()
    if not logo:
        return ""
    if is_online_logo(logo):
        cache = logo_cache_path(logo)
        if os.path.exists(cache):
            return cache
        legacy = logo_legacy_path(logo)
        if legacy and os.path.exists(legacy):
            try:  # 顺手迁入扁平缓存，之后可删 land/out
                os.makedirs(LOGO_DIR, exist_ok=True)
                shutil.copyfile(legacy, cache)
                return cache
            except Exception:
                return legacy
        return ""
    path = logo if os.path.isabs(logo) else os.path.join(
        BASE_DIR, logo.replace("/", os.sep))
    if os.path.exists(path):
        return path
    # 旧相对路径 logo/land|out/xxx 且文件已删：退到扁平缓存同名文件
    flat = os.path.join(LOGO_DIR, os.path.basename(path))
    return flat if os.path.exists(flat) else ""


def logo_download_url(logo):
    """logo 字段 → 可下载的在线地址（在线原样，旧本地相对路径转在线）。"""
    logo = (logo or "").strip()
    if is_online_logo(logo):
        return logo
    migrated = migrate_logo_url(logo)
    return migrated if is_online_logo(migrated) else ""


def download_logo(url):
    """下载在线图标到扁平缓存，成功返回缓存路径，失败返回 ""。"""
    cache = logo_cache_path(url)
    if os.path.exists(cache):
        return cache
    # UTF-8 中文原名地址请求时编码（存储/编辑保持原名）
    req_url = quote(url, safe=":/?#[]@!$&'()*+,;=~%")
    try:
        if HAS_REQUESTS:
            r = requests.get(req_url, headers={"User-Agent": UA},
                             timeout=15)
            r.raise_for_status()
            data = r.content
        else:
            import urllib.request
            req = urllib.request.Request(req_url,
                                         headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = resp.read()
    except Exception:
        return ""
    # 只缓存真实图片（防 404 页/HTML 误存）
    if not (data.startswith(b"\x89PNG") or data.startswith(b"\xff\xd8")
            or data.startswith(b"GIF8")
            or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")):
        return ""
    try:
        os.makedirs(LOGO_DIR, exist_ok=True)
        tmp = cache + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, cache)
    except Exception:
        return ""
    return cache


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


# ---------------- 圆角控件（Canvas 绘制，深色细边框） ----------------
def draw_round_rect(canvas, x1, y1, x2, y2, r, **kw):
    """Canvas 圆角矩形（smooth 多边形）。"""
    r = min(r, (x2 - x1) / 2, (y2 - y1) / 2)
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
           x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
           x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return canvas.create_polygon(pts, smooth=True, splinesteps=24, **kw)


def apply_dark_titlebar(window):
    """Windows 标题栏深色融合（DWM）：深色模式 + 标题栏色=顶栏色，
    保留系统最小化/最大化/关闭；非 Windows / 旧系统降级不报错。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id()) \
            or window.winfo_id()
        dwm = ctypes.windll.dwmapi

        def set_attr(attr, value):
            v = ctypes.c_int(value)
            return dwm.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))

        def colorref(hex_color):
            h = hex_color.lstrip("#")
            r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
            return r | (g << 8) | (b << 16)  # COLORREF 为 BGR 序

        ok = set_attr(20, 1) == 0          # IMMERSIVE_DARK_MODE (Win10 20H1+/Win11)
        if not ok:
            set_attr(19, 1)                # 旧版 Win10 属性号
        set_attr(35, colorref(BG_HEAD))    # CAPTION_COLOR 标题栏底色
        set_attr(36, colorref(TEXT))       # TEXT_COLOR 标题文字
        set_attr(34, colorref(BORDER))     # BORDER_COLOR 窗口边框
        return True
    except Exception:
        return False


class RoundedScrollbar(tk.Canvas):
    """自绘圆角滚动条（图2样式）：轨道比背景稍亮，滑块蓝色圆角。
    接口兼容 tk.Scrollbar：command 回调 + set(first,last)。
    支持拖动滑块、点击轨道翻页、滚轮。"""

    def __init__(self, parent, orient="vertical", command=None, bg=BG):
        self.orient = orient
        self.command = command
        self._first, self._last = 0.0, 1.0
        self._drag = None
        self._hover = False
        thick = 14
        super().__init__(
            parent, width=thick if orient == "vertical" else 100,
            height=100 if orient == "vertical" else thick,
            bg=bg, highlightthickness=0, bd=0)
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._motion)
        self.bind("<ButtonRelease-1>", lambda e: setattr(self, "_drag", None))
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<MouseWheel>", self._wheel)
        self.bind("<Button-4>", self._wheel)
        self.bind("<Button-5>", self._wheel)

    def set(self, first, last):
        try:
            self._first, self._last = float(first), float(last)
        except Exception:
            return
        self._draw()

    def _set_hover(self, on):
        self._hover = on
        self._draw()

    def _geom(self):
        w, h = max(self.winfo_width(), 1), max(self.winfo_height(), 1)
        length = h if self.orient == "vertical" else w
        span = max(0.0, min(1.0, self._last - self._first))
        thumb = max(28, int(length * span)) if span < 1 else length
        start = int((length - thumb) * (
            self._first / (1 - span) if span < 1 else 0))
        return w, h, length, thumb, start

    def _draw(self):
        self.delete("all")
        w, h, length, thumb, start = self._geom()
        # 轨道：圆角、比背景稍亮
        draw_round_rect(self, 1, 1, w - 1, h - 1, min(w, h) / 2 - 1,
                        fill=SCROLL_TRACK, outline="", width=0)
        if self._last - self._first >= 0.999:
            return
        fill = ACCENT_DARK if (self._hover or self._drag) else SCROLL_THUMB
        if self.orient == "vertical":
            draw_round_rect(self, 2, start + 2, w - 2, start + thumb - 2,
                            (w - 4) / 2, fill=fill, outline="", width=0)
        else:
            draw_round_rect(self, start + 2, 2, start + thumb - 2, h - 2,
                            (h - 4) / 2, fill=fill, outline="", width=0)

    def _pos(self, e):
        return e.y if self.orient == "vertical" else e.x

    def _press(self, e):
        if not self.command:
            return
        _w, _h, length, thumb, start = self._geom()
        pos = self._pos(e)
        if start <= pos <= start + thumb:
            self._drag = pos - start
        else:  # 点击轨道翻页
            self.command("scroll", 1 if pos > start + thumb else -1,
                         "pages")

    def _motion(self, e):
        if self._drag is None or not self.command:
            return
        _w, _h, length, thumb, _s = self._geom()
        if length <= thumb:
            return
        frac = (self._pos(e) - self._drag) / (length - thumb)
        span = self._last - self._first
        self.command("moveto", max(0.0, min(1 - span, frac * (1 - span))))

    def _wheel(self, e):
        if not self.command:
            return
        if getattr(e, "num", None) == 4:
            n = -3
        elif getattr(e, "num", None) == 5:
            n = 3
        else:
            n = int(-e.delta / 40) or (-1 if e.delta > 0 else 1)
        self.command("scroll", n, "units")


class DragGhost(tk.Toplevel):
    """拖拽幽灵：半透明置顶跟随鼠标（图标+文字，不放大不倾斜）。
    Windows/macOS 支持 -alpha；不支持时退化为不透明。"""

    def __init__(self, parent, w, h, draw):
        super().__init__(parent)
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        try:
            self.attributes("-alpha", 0.72)
        except tk.TclError:
            pass
        cv = tk.Canvas(self, width=w, height=h, bg=BG,
                       highlightthickness=0, bd=0)
        cv.pack()
        draw(cv)
        self._gw, self._gh = w, h

    def move(self, x_root, y_root, dx=None, dy=None):
        dx = self._gw // 2 if dx is None else dx
        dy = self._gh // 2 if dy is None else dy
        self.geometry(f"+{int(x_root - dx)}+{int(y_root - dy)}")
        self.lift()


def ease_out(t):
    return 1 - (1 - t) ** 3


def _parent_bg(parent):
    try:
        return parent["bg"]
    except Exception:
        return BG


class RoundedButton(tk.Canvas):
    """圆角按钮（替代 tk.Button 的直角+白色 highlight 边框）。"""

    def __init__(self, parent, text, command=None, primary=False,
                 font_size=10, padx=16, height=34, radius=9):
        self._font = tkfont.Font(family=FONT, size=font_size,
                                 weight="bold" if primary else "normal")
        w = self._font.measure(text) + padx * 2
        super().__init__(parent, width=w, height=height,
                         bg=_parent_bg(parent), highlightthickness=0,
                         bd=0, cursor="hand2")
        self._text, self._command = text, command
        self._primary, self._radius = primary, radius
        self._bw, self._bh = w, height  # 注意:不能用 self._w(tk内部控件路径)
        self._rect = draw_round_rect(self, 1, 1, w - 1, height - 1, radius,
                                     fill="", outline="")
        self._label = self.create_text(w / 2, height / 2, text=text,
                                       font=self._font)
        self._paint()
        self.bind("<Enter>", lambda e: self._paint(hover=True))
        self.bind("<Leave>", lambda e: self._paint())
        self.bind("<Button-1>", lambda e: self._command and self._command())

    def _paint(self, hover=False):
        if self._primary:
            fill = ACCENT_DARK if hover else ACCENT
            outline, fg = fill, "white"
        else:
            fill = SEL_BG if hover else BG_CHIP
            outline = BORDER_HOVER if hover else BORDER
            fg = TEXT
        self.itemconfig(self._rect, fill=fill, outline=outline, width=1)
        self.itemconfig(self._label, fill=fg)

    def set_primary(self, on):
        self._primary = bool(on)
        self._paint()

    def config(self, **kw):
        if "text" in kw:
            self._text = kw.pop("text")
            self.itemconfig(self._label, text=self._text)
        if kw:
            return super().config(**kw)
    configure = config


class RoundedEntry(tk.Canvas):
    """圆角输入框外框 + 内嵌 Entry（无白色边框，聚焦时柔和蓝边）。"""

    def __init__(self, parent, width=30):
        w = int(width * 7.4) + 24
        h = 34
        super().__init__(parent, width=w, height=h, bg=_parent_bg(parent),
                         highlightthickness=0, bd=0)
        self._h = h
        self._rect = draw_round_rect(self, 1, 1, w - 1, h - 1, 9,
                                     fill=BG_INPUT, outline=BORDER, width=1)
        self._entry = tk.Entry(self, width=1, font=(FONT, 10),
                               bg=BG_INPUT, fg=TEXT,
                               insertbackground=TEXT, bd=0, relief="flat",
                               highlightthickness=0,
                               selectbackground=SEL_BG,
                               selectforeground=TEXT)
        self._win = self.create_window(12, h / 2, window=self._entry,
                                       anchor="w", width=w - 24, height=22)
        self._focused = False
        self._entry.bind("<FocusIn>", lambda e: self._set_focus(True))
        self._entry.bind("<FocusOut>", lambda e: self._set_focus(False))
        self.bind("<Configure>", self._on_configure)
        self.bind("<Button-1>", lambda e: self._entry.focus_set())

    def _set_focus(self, on):
        # 整个圆角外框高亮（四边），不只是右边
        self._focused = on
        self.itemconfig(self._rect,
                        outline=ACCENT if on else BORDER,
                        width=2 if on else 1)

    def _on_configure(self, e):
        if e.width > 4 and e.width != getattr(self, "_last_w", None):
            self._last_w = e.width
            tk.Canvas.delete(self, self._rect)
            foc = getattr(self, "_focused", False)
            self._rect = draw_round_rect(
                self, 1, 1, e.width - 1, self._h - 1, 9, fill=BG_INPUT,
                outline=ACCENT if foc else BORDER, width=2 if foc else 1)
            self.tag_lower(self._rect)
            self.itemconfigure(self._win, width=e.width - 24)

    def get(self):
        return self._entry.get()

    def insert(self, index, text):
        r = self._entry.insert(index, text)
        self._entry.xview_moveto(0)  # 防长文本插入后首字被遮
        return r

    def delete(self, first, last=None):
        return self._entry.delete(first, last)

    def bind(self, seq=None, func=None, add=None):
        # 键盘事件绑到内嵌 Entry（如搜索框 KeyRelease）
        if seq and ("Key" in seq or "Focus" in seq):
            return self._entry.bind(seq, func, add)
        return super().bind(seq, func, add)

    def focus_set(self):
        self._entry.focus_set()



class RoundedCombobox(tk.Canvas):
    """圆角下拉框：整框聚焦高亮，可选也可输入新值。"""

    def __init__(self, parent, values=(), width=30):
        w = int(width * 7.4) + 24
        h = 34
        super().__init__(parent, width=w, height=h, bg=_parent_bg(parent),
                         highlightthickness=0, bd=0)
        self._h = h
        self._focused = False
        self._rect = draw_round_rect(self, 1, 1, w - 1, h - 1, 9,
                                     fill=BG_INPUT, outline=BORDER, width=1)
        self._box = ttk.Combobox(self, width=1, values=list(values),
                                 style="Dark.TCombobox")
        self._win = self.create_window(12, h / 2, window=self._box,
                                       anchor="w", width=w - 24, height=24)
        self._box.bind("<FocusIn>", lambda e: self._set_focus(True))
        self._box.bind("<FocusOut>", lambda e: self._set_focus(False))
        self.bind("<Configure>", self._on_configure)

    def _set_focus(self, on):
        self._focused = on
        self.itemconfig(self._rect, outline=ACCENT if on else BORDER,
                        width=2 if on else 1)

    def _on_configure(self, e):
        if e.width > 4 and e.width != getattr(self, "_last_w", None):
            self._last_w = e.width
            tk.Canvas.delete(self, self._rect)
            self._rect = draw_round_rect(
                self, 1, 1, e.width - 1, self._h - 1, 9, fill=BG_INPUT,
                outline=ACCENT if self._focused else BORDER,
                width=2 if self._focused else 1)
            self.tag_lower(self._rect)
            self.itemconfigure(self._win, width=e.width - 24)

    def get(self):
        return self._box.get()

    def set(self, v):
        self._box.set(v)

    def insert(self, index, text):
        self._box.insert(index, text)

    def delete(self, first, last=None):
        self._box.delete(first, last)


class RoundedPanel(tk.Canvas):
    """圆角面板：Canvas 画圆角底+深色细边，内嵌 Frame 放子控件。"""

    def __init__(self, parent, fill=BG_PANEL, radius=14, padx=14, pady=10,
                 expand_inner=False):
        super().__init__(parent, bg=_parent_bg(parent),
                         highlightthickness=0, bd=0, height=10)
        self._fill, self._radius = fill, radius
        self._padx, self._pady = padx, pady
        self._expand = expand_inner
        self._rect = None
        self.inner = tk.Frame(self, bg=fill)
        self._win = self.create_window(padx, pady, window=self.inner,
                                       anchor="nw")
        self.inner.bind("<Configure>", self._on_inner)
        self.bind("<Configure>", self._on_configure)

    def _sync_height(self):
        if not self._expand:
            h = self.inner.winfo_reqheight() + self._pady * 2
            if h > self._pady * 2 and abs(h - self.winfo_height()) > 1:
                self.config(height=h)

    def _on_inner(self, e):
        self._sync_height()

    def _on_configure(self, e):
        if e.width <= 4 or e.height <= 4:
            return
        if self._rect is not None:
            tk.Canvas.delete(self, self._rect)
        self._rect = draw_round_rect(self, 1, 1, e.width - 1, e.height - 1,
                                     self._radius, fill=self._fill,
                                     outline=BORDER, width=1)
        self.tag_lower(self._rect)
        if self._expand:
            self.itemconfigure(self._win, width=e.width - self._padx * 2,
                               height=e.height - self._pady * 2)
        else:
            # 只定宽，高度由 inner 自然高度决定（height=0 会塌陷）
            self.itemconfigure(self._win, width=e.width - self._padx * 2)
            self.after_idle(self._sync_height)


class StatCard(tk.Canvas):
    """顶部统计圆角卡；command 非空时可点击筛选，active 高亮。"""

    def __init__(self, parent, title, fg, command=None):
        w, h = 112, 62
        super().__init__(parent, width=w, height=h, bg=_parent_bg(parent),
                         highlightthickness=0, bd=0,
                         cursor="hand2" if command else "")
        self._rect = draw_round_rect(self, 1, 1, w - 1, h - 1, 12,
                                     fill=BG_CARD, outline=BORDER, width=1)
        self._num = self.create_text(
            w / 2, 24, text="0", fill=fg,
            font=tkfont.Font(family=FONT, size=16, weight="bold"))
        self.create_text(w / 2, 47, text=title, fill=MUTED,
                         font=tkfont.Font(family=FONT, size=8))
        self._command = command
        self._active = False
        if command:
            self.bind("<Button-1>", lambda e: command())
            self.bind("<Enter>", lambda e: self._paint(hover=True))
            self.bind("<Leave>", lambda e: self._paint())

    def _paint(self, hover=False):
        self.itemconfig(
            self._rect,
            fill=SEL_BG if self._active else BG_CARD,
            outline=ACCENT if (self._active or hover) else BORDER,
            width=2 if self._active else 1)

    def set_active(self, on):
        self._active = bool(on)
        self._paint()

    def config(self, **kw):
        if "text" in kw:
            self.itemconfig(self._num, text=kw.pop("text"))
        if kw:
            return super().config(**kw)
    configure = config


CARD_W, CARD_H = 180, 152


class CardWall(tk.Frame):
    """台标墙：Canvas 圆角卡片网格 + 滚动 + 自适应列数。分批渲染。"""

    def __init__(self, parent, app, on_double, on_reorder=None,
                 on_drop_group=None):
        super().__init__(parent, bg=BG)
        self.app = app
        self.on_double = on_double
        self.on_reorder = on_reorder  # 回调(可见idx新顺序列表)
        self.on_drop_group = on_drop_group  # 回调(idx,x_root,y_root)->bool
        self._anim = {}       # idx -> after id
        self._pos = {}        # idx -> (x,y) 当前 place 坐标
        self._drag = None
        self.entries = []
        self.cards = {}            # idx -> {cv,rect,logo,badge}
        self.selected = set()
        self.cols = 0
        self._token = 0
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0, bd=0)
        self.vsb = RoundedScrollbar(self, orient="vertical",
                                    command=self.canvas.yview, bg=BG)
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.vsb.pack(side="right", fill="y")
        self.inner = tk.Frame(self.canvas, bg=BG)
        self._win = self.canvas.create_window((0, 0), window=self.inner,
                                              anchor="nw")
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", self._on_resize)
        for w in (self.canvas, self.inner):
            w.bind("<MouseWheel>", self._wheel)
            w.bind("<Button-4>", self._wheel)
            w.bind("<Button-5>", self._wheel)

    def _wheel(self, e):
        if getattr(e, "num", None) == 4:
            self.canvas.yview_scroll(-3, "units")
        elif getattr(e, "num", None) == 5:
            self.canvas.yview_scroll(3, "units")
        else:
            self.canvas.yview_scroll(int(-e.delta / 40) or
                                     (-1 if e.delta > 0 else 1), "units")

    def _on_resize(self, e):
        self.canvas.itemconfigure(self._win, width=e.width)
        cols = max(1, (e.width - 8) // (CARD_W + 12))
        if cols != self.cols:
            self.cols = cols
            self._relayout()

    def render(self, entries):
        self.entries = entries
        self._token += 1
        token = self._token
        for c in self.cards.values():
            c["cv"].destroy()
        self.cards = {}
        self.canvas.yview_moveto(0)
        self._render_chunk(token, 0)

    def _render_chunk(self, token, start):
        if token != self._token:
            return
        end = min(len(self.entries), start + 90)
        for pos in range(start, end):
            self._make_card(self.entries[pos])
        self._relayout()
        if end < len(self.entries):
            self.after(1, lambda: self._render_chunk(token, end))

    def _slot_xy(self, pos):
        return (6 + (pos % self.cols) * (CARD_W + 12),
                6 + (pos // self.cols) * (CARD_H + 12))

    def _relayout(self, skip_idx=None, gap_pos=None, animate=False):
        if not self.cols:
            w = self.canvas.winfo_width()
            self.cols = max(1, (w - 8) // (CARD_W + 12)) if w > 50 else 6
        pos = 0
        for ent in self.entries:
            if ent["idx"] == skip_idx:
                continue
            if gap_pos is not None and pos == gap_pos:
                pos += 1
            x, y = self._slot_xy(pos)
            pos += 1
            card = self.cards.get(ent["idx"])
            if card is None:
                continue
            if animate:
                self._slide(ent["idx"], x, y)
            else:
                card["cv"].place(x=x, y=y)
                self._pos[ent["idx"]] = (x, y)
        rows = (pos + self.cols - 1) // self.cols if pos else 0
        self.inner.configure(
            width=self.cols * (CARD_W + 12) + 6,
            height=max(1, rows * (CARD_H + 12) + 6))
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _slide(self, idx, tx, ty, dur=180):
        """卡片滑动让位动画（只动可见区，约180ms缓动）。"""
        card = self.cards.get(idx)
        if card is None:
            return
        sx, sy = self._pos.get(idx, (tx, ty))
        if (sx, sy) == (tx, ty):
            return
        # 只动画视口附近卡片，远处直接落位（694张不卡）
        top = self.canvas.canvasy(0) - CARD_H * 2
        bot = self.canvas.canvasy(self.canvas.winfo_height()) + CARD_H * 2
        if not (top <= sy <= bot or top <= ty <= bot):
            card["cv"].place(x=tx, y=ty)
            self._pos[idx] = (tx, ty)
            return
        old = self._anim.pop(idx, None)
        if old:
            self.after_cancel(old)
        steps = 12

        def frame(i=0):
            if not card["cv"].winfo_exists():
                return
            i += 1
            t = ease_out(i / steps)
            x, y = sx + (tx - sx) * t, sy + (ty - sy) * t
            card["cv"].place(x=x, y=y)
            self._pos[idx] = (x, y)
            if i < steps:
                self._anim[idx] = self.after(dur // steps, frame, i)
            else:
                self._pos[idx] = (tx, ty)
                self._anim.pop(idx, None)
        frame()

    def _make_card(self, ent):
        idx = ent["idx"]
        cv = tk.Canvas(self.inner, width=CARD_W, height=CARD_H, bg=BG,
                       highlightthickness=0, bd=0, cursor="hand2")
        rect = draw_round_rect(cv, 1, 1, CARD_W - 1, CARD_H - 1, 14,
                               fill=BG_CARD, outline=BORDER, width=1)
        # 台标区深蓝灰底（对齐空间）：比卡片稍亮，台标等比居中
        logo_rect = draw_round_rect(cv, 12, 10, CARD_W - 12, 86, 10,
                                    fill=LOGO_BG, outline="", width=0)
        img = self.app.logo_image(ent.get("logo", ""), ent["name"], 132, 66)
        if img:
            logo_item = cv.create_image(CARD_W / 2, 48, image=img)
            cv._img = img  # 防 GC
        else:
            logo_item = cv.create_text(
                CARD_W / 2, 48, text=(ent["name"][:1] or "?"), fill=MUTED,
                font=tkfont.Font(family=FONT, size=26, weight="bold"))
        name = ent["name"] if len(ent["name"]) <= 14 else ent["name"][:13] + "…"
        cv.create_text(CARD_W / 2, 102, text=name, fill=TEXT,
                       font=tkfont.Font(family=FONT, size=10, weight="bold"))
        sub = ent.get("sub") or ent.get("group", "")
        cv.create_text(CARD_W / 2, 122, text=sub, fill=MUTED,
                       font=tkfont.Font(family=FONT, size=8))
        badge_item = cv.create_text(
            CARD_W / 2, 140, text=ent.get("badge", ""),
            fill=ent.get("badge_fg", MUTED),
            font=tkfont.Font(family=FONT, size=8, weight="bold"))
        cv.bind("<Button-1>", lambda e, i=idx: self._press(e, i))
        cv.bind("<B1-Motion>", self._drag_motion)
        cv.bind("<ButtonRelease-1>", self._drag_release)
        cv.bind("<Double-Button-1>", lambda e, i=idx: self.on_double(i))
        cv.bind("<MouseWheel>", self._wheel)
        cv.bind("<Button-4>", self._wheel)
        cv.bind("<Button-5>", self._wheel)
        cv.bind("<Enter>", lambda e, i=idx: self._hover(i, True))
        cv.bind("<Leave>", lambda e, i=idx: self._hover(i, False))
        self.cards[idx] = {"cv": cv, "rect": rect, "logo": logo_item,
                           "logo_rect": logo_rect, "badge": badge_item}
        self._paint_card(idx)

    def _paint_card(self, idx, hover=False):
        card = self.cards.get(idx)
        if card is None:
            return
        sel = idx in self.selected
        # 悬停整卡高亮：卡片底+台标区整体提亮，边框同步（非局部）
        card["cv"].itemconfig(
            card["rect"],
            fill=BG_CARD_HOVER if (hover or sel) else BG_CARD,
            outline=ACCENT if sel else (BORDER_HOVER if hover else BORDER),
            width=2 if sel else 1)
        if card.get("logo_rect") is not None:
            card["cv"].itemconfig(
                card["logo_rect"],
                fill=LOGO_BG_HOVER if (hover or sel) else LOGO_BG)

    def _hover(self, idx, on):
        self._paint_card(idx, hover=on)

    def _click(self, e, idx):
        if e.state & 0x0004:  # Ctrl 多选
            self.selected.symmetric_difference_update({idx})
        else:
            self.selected = {idx}
        self._paint_selection()

    def _press(self, e, idx):
        self._click(e, idx)
        card = self.cards.get(idx)
        self._drag = {"idx": idx, "x": e.x_root, "y": e.y_root,
                      "active": False,
                      "order": [x["idx"] for x in self.entries],
                      "target": None, "ghost": None,
                      "dx": e.x, "dy": e.y}

    def _make_ghost(self, ent):
        def draw(cv):
            draw_round_rect(cv, 1, 1, CARD_W - 1, CARD_H - 1, 14,
                            fill=BG_CARD, outline=ACCENT, width=2)
            draw_round_rect(cv, 12, 10, CARD_W - 12, 86, 10,
                            fill=LOGO_BG, outline="", width=0)
            img = self.app.logo_image(ent.get("logo", ""), ent["name"],
                                      132, 66)
            if img:
                cv.create_image(CARD_W / 2, 48, image=img)
                cv._img = img
            else:
                cv.create_text(CARD_W / 2, 48,
                               text=(ent["name"][:1] or "?"), fill=MUTED,
                               font=tkfont.Font(family=FONT, size=26,
                                                weight="bold"))
            name = ent["name"] if len(ent["name"]) <= 14 \
                else ent["name"][:13] + "…"
            cv.create_text(CARD_W / 2, 102, text=name, fill=TEXT,
                           font=tkfont.Font(family=FONT, size=10,
                                            weight="bold"))
            cv.create_text(CARD_W / 2, 122,
                           text=ent.get("sub") or ent.get("group", ""),
                           fill=MUTED,
                           font=tkfont.Font(family=FONT, size=8))
        return DragGhost(self, CARD_W, CARD_H, draw)

    def _drag_motion(self, e):
        d = self._drag
        if not d or not self.on_reorder or not self.cols:
            return
        if not d["active"]:
            if abs(e.x_root - d["x"]) + abs(e.y_root - d["y"]) < 8:
                return
            d["active"] = True
            ent = next(x for x in self.entries if x["idx"] == d["idx"])
            d["ghost"] = self._make_ghost(ent)
            card = self.cards.get(d["idx"])
            if card:
                card["cv"].place_forget()  # 原位不留占位，网格立即合拢
            d["target"] = d["order"].index(d["idx"])
            self._relayout(skip_idx=d["idx"], gap_pos=d["target"],
                           animate=True)
        d["ghost"].move(e.x_root, e.y_root, d["dx"], d["dy"])
        # 实时落点：指针所在格，其他卡滑动让位留空隙
        ix = e.x_root - self.inner.winfo_rootx()
        iy = e.y_root - self.inner.winfo_rooty()
        col = max(0, min(self.cols - 1, int(ix // (CARD_W + 12))))
        row = max(0, int(iy // (CARD_H + 12)))
        target = max(0, min(len(d["order"]) - 1, row * self.cols + col))
        if target != d["target"]:
            d["target"] = target
            self._relayout(skip_idx=d["idx"], gap_pos=target,
                           animate=True)

    def _drag_release(self, e):
        d, self._drag = self._drag, None
        if not d or not d.get("active"):
            return
        if d.get("ghost"):
            d["ghost"].destroy()
        # 跨组：松手在分组 chip 上则改分组
        if self.on_drop_group and \
                self.on_drop_group(d["idx"], e.x_root, e.y_root):
            return
        order = [x for x in d["order"] if x != d["idx"]]
        order.insert(d["target"], d["idx"])
        by_idx = {x["idx"]: x for x in self.entries}
        self.entries = [by_idx[i] for i in order]
        self._relayout(animate=True)
        if self.on_reorder:
            self.on_reorder(order)
        self._paint_selection()

    def _paint_selection(self):
        for idx in self.cards:
            self._paint_card(idx)

    def set_selected(self, idxs):
        self.selected = set(idxs)
        self._paint_selection()

    def update_logo(self, logo):
        """图标下载完成后刷新用到该 logo 的卡片（不整墙重渲染）。"""
        for ent in self.entries:
            if ent.get("logo") != logo:
                continue
            card = self.cards.get(ent["idx"])
            if card is None:
                continue
            img = self.app.logo_image(logo, ent["name"], 132, 66)
            if img:
                cv = card["cv"]
                cv.delete(card["logo"])
                card["logo"] = cv.create_image(CARD_W / 2, 48, image=img)
                cv._img = img

    def update_badge(self, idx, badge, fg):
        ent = next((x for x in self.entries if x["idx"] == idx), None)
        if ent is not None:
            ent["badge"], ent["badge_fg"] = badge, fg
        card = self.cards.get(idx)
        if card is not None:
            card["cv"].itemconfig(card["badge"], text=badge, fill=fg)


class ChipRow(tk.Frame):
    """横向滚动的分组筛选圆角 chips。
    分组管理：＋新增、双击改名、右键删除/改名、拖拽排序
    （「全部分组」固定首位不可改）。回调均可空。"""

    def __init__(self, parent, on_pick, on_add=None, on_rename=None,
                 on_delete=None, on_reorder=None):
        super().__init__(parent, bg=BG_PANEL)
        self.on_pick = on_pick
        self.on_add, self.on_rename = on_add, on_rename
        self.on_delete, self.on_reorder = on_delete, on_reorder
        self.groups = []
        self._chip_drag = None
        self.value = "全部分组"
        self.buttons = {}
        self.canvas = tk.Canvas(self, bg=BG_PANEL, height=36,
                                highlightthickness=0, bd=0)
        self.canvas.pack(fill="x", expand=True)
        self.inner = tk.Frame(self.canvas, bg=BG_PANEL)
        self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<MouseWheel>", lambda e: self.canvas.xview_scroll(
            int(-e.delta / 40) or (-1 if e.delta > 0 else 1), "units"))

    def set_groups(self, groups):
        self.groups = list(groups)
        for b in self.buttons.values():
            b.destroy()
        self.buttons = {}
        if self.value not in groups:
            self.value = "全部分组"
        for g in groups:
            b = self._make_chip(g)
            b.pack(side="left", padx=3, pady=4)
            self.buttons[g] = b
        if self.on_add:
            b = self._make_chip("＋ 分组", add=True)
            b.pack(side="left", padx=3, pady=4)
            self.buttons["__add__"] = b
        self._paint()

    def _make_chip(self, g, add=False):
        f = tkfont.Font(family=FONT, size=9)
        w = f.measure(g) + 28
        h = 28
        cv = tk.Canvas(self.inner, width=w, height=h, bg=BG_PANEL,
                       highlightthickness=0, bd=0, cursor="hand2")
        cv._rect = draw_round_rect(cv, 1, 1, w - 1, h - 1, 14,
                                   fill=BG_CHIP, outline=BORDER, width=1)
        cv._label = cv.create_text(w / 2, h / 2, text=g, fill=MUTED, font=f)
        if add:
            cv.bind("<Button-1>", lambda e: self.on_add and self.on_add())
        else:
            cv.bind("<Button-1>", lambda e, v=g: self._chip_press(e, v))
            cv.bind("<B1-Motion>", self._chip_motion)
            cv.bind("<ButtonRelease-1>", self._chip_release)
            if g != "全部分组":
                cv.bind("<Double-Button-1>",
                        lambda e, v=g: self.on_rename and self.on_rename(v))
                cv.bind("<Button-3>", lambda e, v=g: self._chip_menu(e, v))
        cv.bind("<Enter>", lambda e, v=g: self._hover(v, True))
        cv.bind("<Leave>", lambda e, v=g: self._hover(v, False))
        return cv

    def _chip_menu(self, e, g):
        menu = tk.Menu(self, tearoff=0, bg=BG_CARD, fg=TEXT,
                       activebackground=SEL_BG, activeforeground=TEXT,
                       bd=0)
        menu.add_command(label=f"重命名分组「{g}」",
                         command=lambda: self.on_rename and self.on_rename(g))
        menu.add_command(label=f"删除分组「{g}」",
                         command=lambda: self.on_delete and self.on_delete(g))
        menu.tk_popup(e.x_root, e.y_root)

    def _chip_press(self, e, g):
        self.pick(g)
        if g != "全部分组" and self.on_reorder:
            b = self.buttons.get(g)
            self._chip_drag = {"g": g, "x": e.x_root, "y": e.y_root,
                               "active": False, "ghost": None,
                               "dx": e.x, "dy": e.y,
                               "w": b.winfo_width() if b else 80,
                               "order": [x for x in self.groups
                                         if x != "全部分组"]}

    def _chip_positions(self, order, skip=None, gap=None):
        """计算 chips 目标 x（全部分组固定首位）。"""
        xs, x = {}, 3
        seq = ["全部分组"] + [g for g in order if g != skip]
        for i, g in enumerate(seq):
            if gap is not None and i - 1 == gap and g != "全部分组":
                x += self._chip_drag["w"] + 6
            xs[g] = x
            b = self.buttons.get(g)
            x += (b.winfo_width() if b else 80) + 6
        return xs

    def _chip_slide(self, xs):
        for g, tx in xs.items():
            b = self.buttons.get(g)
            if b is None:
                continue
            sx = b.winfo_x()
            if sx == tx:
                b.place(x=tx, y=4)
                continue
            steps = 10

            def frame(i=0, b=b, sx=sx, tx=tx):
                if not b.winfo_exists():
                    return
                i += 1
                b.place(x=sx + (tx - sx) * ease_out(i / steps), y=4)
                if i < steps:
                    self.after(16, frame, i)
            frame()

    def _chip_motion(self, e):
        d = self._chip_drag
        if not d:
            return
        if not d["active"]:
            if abs(e.x_root - d["x"]) + abs(e.y_root - d["y"]) < 8:
                return
            d["active"] = True
            w, h = d["w"], 28

            def draw(cv, g=d["g"], w=w, h=h):
                draw_round_rect(cv, 1, 1, w - 1, h - 1, 14,
                                fill=BG_CHIP, outline=ACCENT, width=2,
                                dash=(5, 3))
                cv.create_text(w / 2, h / 2, text=g, fill=TEXT,
                               font=tkfont.Font(family=FONT, size=9))
            d["ghost"] = DragGhost(self, w, h, draw)
            b = self.buttons.get(d["g"])
            if b:
                b.place_forget()
            for g in self.buttons:
                if g != d["g"]:
                    bb = self.buttons[g]
                    bb.pack_forget()
                    bb.place(x=bb.winfo_x(), y=4)
            d["gap"] = d["order"].index(d["g"])
            self._chip_slide(self._chip_positions(
                d["order"], skip=d["g"], gap=d["gap"]))
        d["ghost"].move(e.x_root, e.y_root, d["dx"], d["dy"])
        # 落点：指针 x 对应槽位
        ix = e.x_root - self.inner.winfo_rootx()
        xs = self._chip_positions(d["order"], skip=d["g"])
        slots = sorted((xs[g], g) for g in d["order"] if g != d["g"])
        gap = sum(1 for x, _ in slots if ix > x)
        gap = max(0, min(len(d["order"]) - 1, gap))
        if gap != d.get("gap"):
            d["gap"] = gap
            self._chip_slide(self._chip_positions(
                d["order"], skip=d["g"], gap=gap))

    def _chip_release(self, e):
        d, self._chip_drag = self._chip_drag, None
        if not d or not d.get("active"):
            return
        if d.get("ghost"):
            d["ghost"].destroy()
        order = [x for x in d["order"] if x != d["g"]]
        order.insert(d.get("gap", len(order)), d["g"])
        self.set_groups(["全部分组"] + order)
        if self.on_reorder:
            self.on_reorder(order)

    def _hover(self, g, on):
        if g == self.value:
            return
        b = self.buttons.get(g)
        if b is not None:
            b.itemconfig(b._rect, fill=SEL_BG if on else BG_CHIP,
                         outline=BORDER_HOVER if on else BORDER)

    def pick(self, v):
        changed = v != self.value
        self.value = v
        self._paint()
        if changed:
            self.on_pick()

    def _paint(self):
        for g, b in self.buttons.items():
            on = g == self.value
            b.itemconfig(b._rect, fill=ACCENT if on else BG_CHIP,
                         outline=ACCENT if on else BORDER)
            b.itemconfig(b._label, fill="white" if on else MUTED)

    def get(self):
        return self.value


class App:
    def __init__(self, root):
        self.root = root
        root.title(APP_NAME)
        root.geometry("1360x860")
        root.minsize(1080, 640)
        root.configure(bg=BG)
        apply_dark_titlebar(root)
        self.items = []
        self.testing = False
        self.stop_event = threading.Event()
        self.result_q = queue.Queue()
        self.test_start = 0
        self.workers_var = tk.IntVar(value=16)
        self.timeout_var = tk.IntVar(value=10)
        self.potplayer_path = find_potplayer()
        self._logo_cache = {}
        self._logo_downloading = set()
        self._logo_failed = set()
        self._logo_pool = ThreadPoolExecutor(max_workers=16)
        self._logo_done_q = queue.Queue()  # 下载线程→主线程（tk 非线程安全）
        self._logo_gen = 0  # 清理缓存后旧下载结果作废
        # 频道库默认打开程序目录 data/channels.json（相对 exe/脚本目录，
        # 不用 cwd）；不存在时 ensure_library 才生成种子并写回同一文件。
        self.library = ensure_library()
        self.settings = load_settings()  # 列表列宽等本地设置
        self.play_group_value = "全部分组"
        self.lib_group_value = "全部分组"
        self.current_tab = "play"
        self.play_stat_filter = None   # ok/fail/logo/nologo
        self.lib_stat_filter = None    # logo/nologo
        self.play_group_order = []     # 频道列表分组顺序（拖拽持久化于内存+导出）
        self.library.setdefault("group_order", [])
        self._build_style()
        self._build_ui()
        self.refresh_play()
        self.refresh_lib()
        root.after(120, self._poll_results)
        root.after(200, self._poll_logo_downloads)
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
                    relief="flat", bordercolor=BG_CARD,
                    lightcolor=BG_CARD, darkcolor=BG_CARD)
        s.map("Dark.Treeview", bordercolor=[("focus", BG_CARD)])
        s.configure("Dark.Treeview.Heading", background=BG_HEAD,
                    foreground=MUTED, font=(FONT, 10, "bold"),
                    relief="flat", borderwidth=0)
        s.map("Dark.Treeview", background=[("selected", SEL_BG)],
              foreground=[("selected", TEXT)])
        s.configure("Dark.Treeview.Heading", bordercolor=BG_HEAD,
                    lightcolor=BG_HEAD, darkcolor=BG_HEAD)
        # 表头悬停高亮与分组 chips 一致（SEL_BG 底 + TEXT 字）
        s.map("Dark.Treeview.Heading",
              background=[("active", SEL_BG)],
              foreground=[("active", TEXT)],
              bordercolor=[("active", BORDER_HOVER)],
              lightcolor=[("active", SEL_BG)],
              darkcolor=[("active", SEL_BG)])
        s.configure("Dark.Horizontal.TProgressbar", background=ACCENT,
                    troughcolor=BG_PANEL, borderwidth=0, thickness=6,
                    bordercolor=BG_PANEL, lightcolor=ACCENT,
                    darkcolor=ACCENT)
        # 下拉/数字框：深色边框，去掉 clam 默认浅色边
        for style in ("Dark.TCombobox", "Dark.TSpinbox"):
            s.configure(style, fieldbackground=BG_INPUT,
                        background=BG_CHIP, foreground=TEXT,
                        font=(FONT, 10), arrowcolor=MUTED, relief="flat",
                        borderwidth=1, bordercolor=BORDER,
                        lightcolor=BG_INPUT, darkcolor=BG_INPUT,
                        selectbackground=BG_INPUT, selectforeground=TEXT,
                        insertcolor=TEXT)
            s.map(style, fieldbackground=[("readonly", BG_INPUT)],
                  foreground=[("readonly", TEXT)],
                  bordercolor=[("focus", ACCENT)])
        # 下拉列表本身
        self.root.option_add("*TCombobox*Listbox.background", BG_CARD)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", SEL_BG)
        self.root.option_add("*TCombobox*Listbox.selectForeground", TEXT)
        self.root.option_add("*TCombobox*Listbox.borderWidth", 0)

    def btn(self, parent, text, command, primary=False):
        return RoundedButton(parent, text, command, primary=primary)

    def entry(self, parent, width=30):
        return RoundedEntry(parent, width=width)

    def label(self, parent, text, bold=False, muted=False, size=10):
        return tk.Label(parent, text=text, bg=parent["bg"],
                        fg=MUTED if muted else TEXT,
                        font=(FONT, size, "bold" if bold else "normal"))

    def panel(self, parent):
        p = RoundedPanel(parent)
        p.pack(fill="x", padx=14, pady=5)
        return p.inner

    def rounded_box(self, parent, expand=False):
        """对话框里的圆角盒，返回 inner Frame。"""
        p = RoundedPanel(parent, expand_inner=expand)
        if expand:
            p.pack(fill="both", expand=True, padx=14, pady=6)
        else:
            p.pack(fill="x", padx=14, pady=8)
        return p.inner

    def tree(self, parent, cols, widths, settings_key=None):
        wrap = RoundedPanel(parent, padx=8, pady=8, expand_inner=True)
        inner = wrap.inner
        tv = ttk.Treeview(inner, columns=[c[0] for c in cols],
                          show="tree headings", style="Dark.Treeview")
        # 列宽：优先恢复上次手动调整（data/settings.json），否则默认
        saved = {}
        if settings_key:
            saved = (self.settings.get("tree_widths") or {}).get(
                settings_key) or {}
        def col_w(key, default):
            try:
                return max(30, int(saved.get(key, default)))
            except Exception:
                return default
        tv.column("#0", width=col_w("#0", 64), anchor="center",
                  stretch=False)
        tv.heading("#0", text="台标")
        for key, title in cols:
            tv.heading(key, text=title)
            tv.column(key, width=col_w(key, widths[key]), stretch=False,
                      anchor="center" if key in
                      ("status", "format", "resp", "count", "region")
                      else "w")
        vsb = RoundedScrollbar(inner, orient="vertical",
                               command=tv.yview, bg=BG_PANEL)
        hsb = RoundedScrollbar(inner, orient="horizontal",
                               command=tv.xview, bg=BG_PANEL)
        tv.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        tv.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns", padx=(4, 0))
        hsb.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        inner.rowconfigure(0, weight=1)
        inner.columnconfigure(0, weight=1)
        if settings_key:
            def _save_widths(e=None, tv=tv, cols=cols, key=settings_key):
                # 只在拖动列分隔线后保存（松手时列宽已定）
                try:
                    if e is not None and tv.identify_region(
                            e.x, e.y) != "separator":
                        return
                except Exception:
                    pass
                tv.after_idle(lambda: self._persist_tree_widths(
                    key, tv, cols))
            tv.bind("<ButtonRelease-1>", _save_widths, add="+")
        return wrap, tv

    def _persist_tree_widths(self, key, tv, cols):
        """手动列宽写入 data/settings.json，下次打开恢复。"""
        try:
            widths = {"#0": tv.column("#0", "width")}
            for k, _t in cols:
                widths[k] = tv.column(k, "width")
        except Exception:
            return
        self.settings.setdefault("tree_widths", {})[key] = widths
        save_settings(self.settings)

    def logo_image(self, logo, name="", w=132, h=66):
        """台标缩略图：在线地址先查本地缓存，未缓存后台下载后刷新卡片；
        缺图/离线/下载失败返回 None（首字占位）。旧本地路径兼容。

        有 Pillow 走高质量缩放；无 Pillow（打包环境常见）用 tkinter
        原生 PhotoImage 加载 PNG/GIF（tk 8.6 支持 PNG）并 subsample
        缩到 w×h 内。jpg/webp 无 Pillow 时无法解码，返回 None 占位。
        """
        path = logo_local_path(logo)
        if not path or not os.path.exists(path):
            self._queue_logo_download(logo)
            return None
        key = (path, w, h, HAS_PIL)
        if key in self._logo_cache:
            return self._logo_cache[key]
        photo = None
        if HAS_PIL:
            try:
                im = Image.open(path).convert("RGBA")
                im.thumbnail((w, h))
                bg = Image.new("RGBA", (w, h), LOGO_BG_RGB + (0,))  # 透明底，透出台标区深蓝灰（悬停可同步提亮）
                bg.alpha_composite(im, ((w - im.width) // 2,
                                        (h - im.height) // 2))
                photo = ImageTk.PhotoImage(bg)
            except Exception:
                photo = None
        if photo is None and os.path.splitext(path)[1].lower() in (
                ".png", ".gif"):
            try:
                img = tk.PhotoImage(file=path)
                iw, ih = img.width(), img.height()
                if iw > w or ih > h:
                    import math
                    factor = max(math.ceil(iw / w), math.ceil(ih / h))
                    img = img.subsample(factor, factor)
                photo = img
            except Exception:
                photo = None
        self._logo_cache[key] = photo
        return photo

    def _queue_logo_download(self, logo):
        """在线图标未缓存时后台下载（去重，失败本会话不重试）。"""
        url = logo_download_url(logo)
        if not url or url in self._logo_downloading \
                or url in self._logo_failed:
            return
        self._logo_downloading.add(url)

        gen = self._logo_gen

        def work():
            path = download_logo(url)
            self._logo_done_q.put((url, path, gen))
        self._logo_pool.submit(work)

    def _poll_logo_downloads(self):
        try:
            while True:
                url, path, gen = self._logo_done_q.get_nowait()
                if gen == self._logo_gen:
                    self._on_logo_downloaded(url, path)
        except queue.Empty:
            pass
        self.root.after(200, self._poll_logo_downloads)

    def _on_logo_downloaded(self, url, path):
        self._logo_downloading.discard(url)
        if not path:
            self._logo_failed.add(url)
            return
        # 清掉该图旧的占位缓存（None），刷新卡片与列表行
        for key in [k for k in self._logo_cache if k[0] == path]:
            del self._logo_cache[key]
        for wall in (getattr(self, "play_wall", None),
                     getattr(self, "lib_wall", None)):
            if wall is not None:
                wall.update_logo(url)
        if hasattr(self, "play_tree"):
            for i, it in enumerate(self.items):
                if it.get("tvg_logo") == url and \
                        self.play_tree.exists(str(i)):
                    img = self.logo_image(url, it["name"], 56, 30)
                    if img:
                        self.play_tree.item(str(i), image=img, text="")
        if hasattr(self, "lib_tree"):
            for i, c in enumerate(self.library["channels"]):
                if c.get("logo") == url and self.lib_tree.exists(str(i)):
                    img = self.logo_image(url, c["name"], 56, 30)
                    if img:
                        self.lib_tree.item(str(i), image=img, text="")
        self.refresh_diag()

    def logo_diag(self):
        """台标诊断：缓存目录路径、已缓存张数、Pillow 可用性。"""
        cached = 0
        if os.path.isdir(LOGO_DIR):
            cached = sum(1 for fn in os.listdir(LOGO_DIR)
                         if fn.lower().endswith(
                             (".png", ".jpg", ".jpeg", ".webp", ".gif"))
                         and os.path.isfile(os.path.join(LOGO_DIR, fn)))
        return cached

    def refresh_diag(self):
        if not hasattr(self, "diag_lbl"):
            return
        cached = self.logo_diag()
        self.diag_lbl.config(
            text=(f"台标缓存 {LOGO_DIR}｜已缓存 {cached} 张｜"
                  f"Pillow {'可用' if HAS_PIL else '未装（原生PNG加载）'}"),
            fg=MUTED)

    def clear_logo_cache(self):
        """清理台标：确认后清空缓存目录，内存缓存同步清，
        卡片/列表台标重新按需下载。"""
        files = []
        if os.path.isdir(LOGO_DIR):
            files = [os.path.join(LOGO_DIR, fn)
                     for fn in os.listdir(LOGO_DIR)
                     if os.path.isfile(os.path.join(LOGO_DIR, fn))]
        if not messagebox.askyesno(
                "清理台标",
                f"将删除台标缓存目录中的 {len(files)} 个文件：\n"
                f"{LOGO_DIR}\n\n删除后使用时会自动重新下载。确定清理？"):
            return
        removed = 0
        for path in files:
            try:
                os.remove(path)
                removed += 1
            except OSError:
                pass
        self._logo_gen += 1
        self._logo_cache.clear()
        self._logo_failed.clear()
        self._logo_downloading.clear()
        self.refresh_diag()
        self.refresh_play()
        self.refresh_lib()
        self.status_lbl.config(text=f"已清理台标缓存 {removed} 张")

    # ---------- 布局 ----------
    def _build_ui(self):
        header = tk.Frame(self.root, bg=BG_HEAD)
        header.pack(fill="x")
        tk.Frame(self.root, bg=BORDER, height=1).pack(fill="x")
        top = tk.Frame(header, bg=BG_HEAD)
        top.pack(fill="x", padx=16, pady=(10, 4))
        tk.Label(top, text="IPTV管理", bg=BG_HEAD, fg=TEXT,
                 font=(FONT, 16, "bold")).pack(side="left")
        tk.Label(top, text="频道列表 · 频道库 · 台标墙", bg=BG_HEAD,
                 fg=MUTED, font=(FONT, 9)).pack(side="left", padx=10,
                                                pady=(6, 0))
        pot = "PotPlayer: 已找到" if self.potplayer_path else "PotPlayer: 未找到"
        self.pot_lbl = tk.Label(top, text=pot, bg=BG_HEAD,
                                fg=OK_FG if self.potplayer_path else MUTED,
                                font=(FONT, 9))
        self.pot_lbl.pack(side="right", pady=(6, 0))
        RoundedButton(top, "设置路径", self.set_potplayer, font_size=9,
                      padx=10, height=28, radius=8).pack(
                          side="right", padx=6, pady=(4, 0))
        # 统计卡片行（按当前页签切换数据，除总数外可点击筛选）
        cards = tk.Frame(header, bg=BG_HEAD)
        cards.pack(fill="x", padx=16, pady=(4, 12))
        self.stat_row = tk.Frame(cards, bg=BG_HEAD)
        self.stat_row.pack(side="left")
        self.stat_cards = {}

        # 圆角页签（替代 ttk.Notebook 的直角浅边页签）
        tabbar = tk.Frame(self.root, bg=BG)
        tabbar.pack(fill="x", padx=14, pady=(10, 2))
        self.tab_btns = {}
        for key, title in (("play", "频道列表"), ("lib", "频道库")):
            b = RoundedButton(tabbar, title,
                              lambda k=key: self._switch_tab(k),
                              font_size=11, padx=24, height=38, radius=11)
            b.pack(side="left", padx=(0, 8))
            self.tab_btns[key] = b
        # 底部状态栏：左提示 + 右台标缓存/Pillow + 清理台标，同一行同色
        statusbar = tk.Frame(self.root, bg=BG_HEAD)
        statusbar.pack(side="bottom", fill="x")
        tk.Frame(self.root, bg=BORDER, height=1).pack(side="bottom",
                                                      fill="x")
        self.status_lbl = tk.Label(statusbar, text="导入本地或在线 m3u 开始",
                                   bg=BG_HEAD, fg=MUTED, font=(FONT, 9))
        self.status_lbl.pack(side="left", padx=14, pady=6)
        RoundedButton(statusbar, "清理台标", self.clear_logo_cache,
                      font_size=9, padx=10, height=26, radius=8).pack(
                          side="right", padx=(6, 12), pady=4)
        self.diag_lbl = tk.Label(statusbar, text="", bg=BG_HEAD, fg=MUTED,
                                 font=(FONT, 9))
        self.diag_lbl.pack(side="right", pady=6)
        self.refresh_diag()
        container = tk.Frame(self.root, bg=BG)
        container.pack(fill="both", expand=True)
        self.tab_play = tk.Frame(container, bg=BG)
        self.tab_lib = tk.Frame(container, bg=BG)
        self._build_play_tab()
        self._build_lib_tab()
        self._switch_tab("play")

    def _switch_tab(self, key):
        self.current_tab = key
        self.tab_play.pack_forget()
        self.tab_lib.pack_forget()
        (self.tab_play if key == "play" else self.tab_lib).pack(
            fill="both", expand=True)
        for k, b in self.tab_btns.items():
            b.set_primary(k == key)
        self._build_stat_cards()
        self.update_stats()

    def _build_stat_cards(self):
        for c in self.stat_cards.values():
            c.destroy()
        self.stat_cards = {}
        if self.current_tab == "play":
            specs = (("total", "频道总数", TEXT, None),
                     ("ok", "有效", OK_FG, "ok"),
                     ("fail", "失效", FAIL_FG, "fail"),
                     ("logo", "有台标", ACCENT, "logo"),
                     ("nologo", "无台标", MUTED, "nologo"))
        else:
            specs = (("total", "频道总数", TEXT, None),
                     ("logo", "有台标", ACCENT, "logo"),
                     ("nologo", "无台标", MUTED, "nologo"))
        for key, title, fg, filt in specs:
            cmd = (lambda f=filt: self._stat_click(f)) if filt else None
            card = StatCard(self.stat_row, title, fg, command=cmd)
            card.pack(side="left", padx=(0, 10))
            self.stat_cards[key] = card

    def _stat_click(self, filt):
        if self.current_tab == "play":
            self.play_stat_filter = None if \
                self.play_stat_filter == filt else filt
            self.refresh_play()
        else:
            self.lib_stat_filter = None if \
                self.lib_stat_filter == filt else filt
            self.refresh_lib()
        self.update_stats()

    def _view_toggle(self, parent, which):
        var = tk.StringVar(value="卡片")
        box = ttk.Combobox(parent, width=7, state="readonly",
                           textvariable=var, values=["卡片", "列表"],
                           style="Dark.TCombobox")
        box.bind("<<ComboboxSelected>>",
                 lambda e: self._set_view(which, var.get()))
        return box

    def _set_view(self, which, mode):
        if which == "play":
            wall, wrap = self.play_wall, self.play_tree_wrap
        else:
            wall, wrap = self.lib_wall, self.lib_tree_wrap
        if mode == "卡片":
            wrap.pack_forget()
            wall.pack(fill="both", expand=True, padx=12, pady=6)
        else:
            wall.pack_forget()
            wrap.pack(fill="both", expand=True, padx=12, pady=6)

    def _build_play_tab(self):
        bar = self.panel(self.tab_play)
        self.btn(bar, "导入本地m3u", self.import_local).pack(side="left", padx=4)
        self.url_entry = self.entry(bar, width=38)
        self.url_entry.pack(side="left", padx=(10, 4))
        self.url_entry.insert(0, "https://")
        self.btn(bar, "导入在线m3u", self.import_online).pack(side="left", padx=4)
        self.btn(bar, "导出m3u", self.export_m3u).pack(side="left", padx=4)
        self.start_btn = self.btn(bar, "开始测试", self.start_test, True)
        self.start_btn.pack(side="left", padx=4)
        self.stop_btn = self.btn(bar, "停止", self.stop_test)
        self.stop_btn.pack(side="left", padx=4)
        self.btn(bar, "播放选中", self.play_selected).pack(side="left", padx=4)
        self.label(bar, "并发", muted=True).pack(side="left", padx=(12, 2))
        ttk.Spinbox(bar, from_=1, to=64, width=5, textvariable=self.workers_var,
                    style="Dark.TSpinbox").pack(side="left")
        self.label(bar, "超时秒", muted=True).pack(side="left", padx=(8, 2))
        ttk.Spinbox(bar, from_=3, to=60, width=5, textvariable=self.timeout_var,
                    style="Dark.TSpinbox").pack(side="left")

        filt = self.panel(self.tab_play)
        row = tk.Frame(filt, bg=BG_PANEL)
        row.pack(fill="x")
        self.label(row, "搜索", bold=True).pack(side="left")
        self.play_search = self.entry(row, width=24)
        self.play_search.pack(side="left", padx=6)
        self.play_search.bind("<KeyRelease>", lambda e: self.refresh_play())
        self.label(row, "状态", bold=True).pack(side="left", padx=(10, 4))
        self.play_status = ttk.Combobox(
            row, width=10, state="readonly", style="Dark.TCombobox",
            values=["全部", "有效", "失效", "未测试"])
        self.play_status.set("全部")
        self.play_status.pack(side="left")
        self.play_status.bind("<<ComboboxSelected>>",
                              lambda e: self.refresh_play())
        self.btn(row, "删除失效项", self.delete_failed).pack(side="left", padx=10)
        self.btn(row, "删除选中", self.delete_selected).pack(side="left", padx=4)
        self.btn(row, "清空", self.clear_all).pack(side="left", padx=4)
        self.label(row, "视图", muted=True).pack(side="left", padx=(10, 4))
        self._view_toggle(row, "play").pack(side="left")
        self.label(row, "单击选中 · Ctrl多选 · 双击详情编辑",
                   muted=True, size=9).pack(side="left", padx=8)
        self.play_chips = ChipRow(
            filt, self.refresh_play,
            on_add=lambda: self.group_add("play"),
            on_rename=lambda g: self.group_rename("play", g),
            on_delete=lambda g: self.group_delete("play", g),
            on_reorder=lambda o: self.group_reorder("play", o))
        self.play_chips.pack(fill="x", pady=(6, 0))
        self.play_chips.set_groups(["全部分组"])

        self.play_wall = CardWall(
            self.tab_play, self, lambda i: self.show_detail(idx=i),
            on_reorder=lambda o: self.channel_reorder("play", o),
            on_drop_group=lambda i, x, y:
                self.drop_on_group("play", i, x, y))
        self.play_wall.pack(fill="both", expand=True, padx=12, pady=6)
        cols = [("name", "频道名称"), ("group", "分组"),
                ("status", "状态"), ("format", "格式"),
                ("resp", "响应(ms)"), ("url", "播放地址")]
        self.play_tree_wrap, self.play_tree = self.tree(
            self.tab_play, cols,
            {"name": 190, "group": 130, "status": 80,
             "format": 100, "resp": 90, "url": 420},
            settings_key="play")
        for st, fg in (("ok", OK_FG), ("fail", FAIL_FG),
                       ("testing", TESTING_FG), ("pending", MUTED)):
            self.play_tree.tag_configure(st, foreground=fg)
        self.play_tree.bind("<Double-1>", self.show_detail)
        self._bind_tree_drag(self.play_tree, "play")

        p = self.panel(self.tab_play)
        self.progress = ttk.Progressbar(p, mode="determinate",
                                        style="Dark.Horizontal.TProgressbar")
        self.progress.pack(fill="x", pady=(2, 2))

    def _build_lib_tab(self):
        bar = self.panel(self.tab_lib)
        self.btn(bar, "＋ 新增频道", lambda: self.edit_lib_channel(None),
                 True).pack(side="left", padx=4)
        self.btn(bar, "编辑选中", self.edit_lib_selected).pack(side="left", padx=4)
        self.btn(bar, "删除选中", self.delete_lib_selected).pack(side="left", padx=4)
        self.btn(bar, "导入频道库", self.import_library).pack(side="left", padx=4)
        self.btn(bar, "导出JSON", lambda: self.export_library("json")).pack(side="left", padx=4)
        self.btn(bar, "导出TXT", lambda: self.export_library("txt")).pack(side="left", padx=4)
        self.label(bar, f"库文件 {LIB_PATH}", muted=True,
                   size=9).pack(side="left", padx=10)

        filt = self.panel(self.tab_lib)
        row = tk.Frame(filt, bg=BG_PANEL)
        row.pack(fill="x")
        self.label(row, "搜索", bold=True).pack(side="left")
        self.lib_search = self.entry(row, width=26)
        self.lib_search.pack(side="left", padx=6)
        self.lib_search.bind("<KeyRelease>", lambda e: self.refresh_lib())
        self.label(row, "视图", muted=True).pack(side="left", padx=(10, 4))
        self._view_toggle(row, "lib").pack(side="left")
        self.lib_stats = self.label(row, "", muted=True)
        self.lib_stats.pack(side="left", padx=12)
        self.lib_chips = ChipRow(
            filt, self.refresh_lib,
            on_add=lambda: self.group_add("lib"),
            on_rename=lambda g: self.group_rename("lib", g),
            on_delete=lambda g: self.group_delete("lib", g),
            on_reorder=lambda o: self.group_reorder("lib", o))
        self.lib_chips.pack(fill="x", pady=(6, 0))

        self.lib_wall = CardWall(
            self.tab_lib, self, lambda i: self.edit_lib_channel(i),
            on_reorder=lambda o: self.channel_reorder("lib", o),
            on_drop_group=lambda i, x, y:
                self.drop_on_group("lib", i, x, y))
        self.lib_wall.pack(fill="both", expand=True, padx=12, pady=6)
        cols = [("name", "频道名称"), ("group", "分组"),
                ("region", "区域"), ("count", "别名数"),
                ("aliases", "别名"), ("logo", "台标(在线地址)")]
        self.lib_tree_wrap, self.lib_tree = self.tree(
            self.tab_lib, cols,
            {"name": 200, "group": 130, "region": 70,
             "count": 70, "aliases": 340, "logo": 260},
            settings_key="lib")
        self.lib_tree.bind("<Double-1>", lambda e: self.edit_lib_selected())
        self._bind_tree_drag(self.lib_tree, "lib")


    # ---------- 分组管理 / 拖拽排序 ----------
    def _group_order(self, which):
        return self.play_group_order if which == "play" \
            else self.library.setdefault("group_order", [])

    def _ordered_groups(self, which):
        if which == "play":
            present = {i.get("group") or "未分组" for i in self.items}
        else:
            present = {c.get("group") or "未分组"
                       for c in self.library["channels"]}
        order = list(dict.fromkeys(self._group_order(which)))
        rest = sorted(g for g in present if g not in order)
        return order + rest

    def _save_group_order(self, which, order):
        if which == "play":
            self.play_group_order = list(order)
        else:
            self.library["group_order"] = list(order)
            save_library(self.library)

    def _ask_text(self, title, label, initial=""):
        dlg = tk.Toplevel(self.root)
        apply_dark_titlebar(dlg)
        dlg.title(title)
        dlg.geometry("420x190")
        dlg.configure(bg=BG)
        dlg.transient(self.root)
        dlg.grab_set()
        inner = self.rounded_box(dlg)
        self.label(inner, label, bold=True).pack(anchor="w", pady=(4, 6))
        ent = self.entry(inner, width=40)
        ent.insert(0, initial)
        ent.pack(fill="x")
        ent.focus_set()
        result = []
        bot = tk.Frame(dlg, bg=BG)
        bot.pack(fill="x", padx=14, pady=10)

        def ok():
            result.append(ent.get().strip())
            dlg.destroy()
        self.btn(bot, "确定", ok, True).pack(side="left", padx=4)
        self.btn(bot, "取消", dlg.destroy).pack(side="right", padx=4)
        dlg.wait_window()
        return result[0] if result else None

    def group_add(self, which):
        name = self._ask_text("新增分组", "分组名称")
        if not name or name == "全部分组":
            return
        order = self._ordered_groups(which)
        if name not in order:
            order.append(name)
            self._save_group_order(which, order)
        (self.refresh_play if which == "play" else self.refresh_lib)()

    def group_rename(self, which, old):
        name = self._ask_text("重命名分组", f"分组「{old}」改名为", old)
        if not name or name == old or name == "全部分组":
            return
        rows = self.items if which == "play" \
            else self.library["channels"]
        order = [name if g == old else g
                 for g in self._ordered_groups(which)]
        for r in rows:
            if (r.get("group") or "未分组") == old:
                r["group"] = name
        self._save_group_order(which, order)
        chips = self.play_chips if which == "play" else self.lib_chips
        if chips.value == old:
            chips.value = name
        (self.refresh_play if which == "play" else self.refresh_lib)()

    def group_delete(self, which, name):
        rows = self.items if which == "play" \
            else self.library["channels"]
        n = sum(1 for r in rows if (r.get("group") or "未分组") == name)
        if not messagebox.askyesno(
                "删除分组",
                f"删除分组「{name}」？其中 {n} 个频道将归入「未分组」。"):
            return
        order = [g for g in self._ordered_groups(which) if g != name]
        for r in rows:
            if (r.get("group") or "未分组") == name:
                r["group"] = "未分组"
        if n and "未分组" not in order:
            order.append("未分组")
        self._save_group_order(which, order)
        chips = self.play_chips if which == "play" else self.lib_chips
        if chips.value == name:
            chips.value = "全部分组"
        (self.refresh_play if which == "play" else self.refresh_lib)()

    def group_reorder(self, which, order):
        self._save_group_order(which, order)
        if which == "play":
            # 频道列表按分组顺序重排（组内顺序不变），导出即此顺序
            rank = {g: i for i, g in enumerate(order)}
            self.items.sort(key=lambda it: rank.get(
                it.get("group") or "未分组", len(rank)))
            self.refresh_play()
        else:
            self.refresh_lib()

    def toast(self, text):
        """底部居中 toast，1.8s 自动消失。"""
        old = getattr(self, "_toast_win", None)
        if old:
            old.destroy()
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            win.attributes("-alpha", 0.92)
        except tk.TclError:
            pass
        f = tkfont.Font(family=FONT, size=10)
        w, h = f.measure(text) + 44, 40
        cv = tk.Canvas(win, width=w, height=h, bg=BG,
                       highlightthickness=0, bd=0)
        cv.pack()
        draw_round_rect(cv, 1, 1, w - 1, h - 1, 12,
                        fill=SEL_BG, outline=ACCENT, width=1)
        cv.create_text(w / 2, h / 2, text=text, fill=TEXT, font=f)
        x = self.root.winfo_rootx() + (self.root.winfo_width() - w) // 2
        y = self.root.winfo_rooty() + self.root.winfo_height() - h - 36
        win.geometry(f"+{x}+{y}")
        self._toast_win = win
        self.root.after(1800, lambda: win.winfo_exists() and win.destroy())

    def drop_on_group(self, which, idx, x_root, y_root):
        """卡片拖到分组 chip 上松手：改分组 + toast。命中返回 True。"""
        chips = self.play_chips if which == "play" else self.lib_chips
        for g, b in chips.buttons.items():
            if g in ("全部分组", "__add__"):
                continue
            if (b.winfo_rootx() <= x_root <= b.winfo_rootx() + b.winfo_width()
                    and b.winfo_rooty() <= y_root
                    <= b.winfo_rooty() + b.winfo_height()):
                rows = self.items if which == "play" \
                    else self.library["channels"]
                if not (0 <= idx < len(rows)):
                    return False
                if (rows[idx].get("group") or "未分组") == g:
                    return False
                rows[idx]["group"] = g
                if which == "lib":
                    save_library(self.library)
                self.toast(f"已移至「{g}」")
                (self.refresh_play if which == "play"
                 else self.refresh_lib)()
                return True
        return False

    def channel_reorder(self, which, visible_order):
        """拖拽排序：可见子集新顺序写回底层列表对应位置。"""
        rows = self.items if which == "play" \
            else self.library["channels"]
        positions = sorted(visible_order)
        picked = [rows[i] for i in visible_order
                  if 0 <= i < len(rows)]
        for pos, row in zip(positions, picked):
            rows[pos] = row
        if which == "lib":
            save_library(self.library)
            self.refresh_lib()
        else:
            self.refresh_play()

    def _bind_tree_drag(self, tree, which):
        """列表拖拽：半透明行幽灵跟随 + 其他行实时让位（Treeview
        无行滑动动画 API，行移动为即时，幽灵/落点效果与卡片一致）。"""
        state = {}

        def press(e):
            iid = tree.identify_row(e.y)
            state.update(iid=iid, x=e.x_root, y=e.y_root, active=False,
                         ghost=None)

        def motion(e):
            if not state.get("iid"):
                return
            if not state["active"]:
                if abs(e.y_root - state["y"]) < 6:
                    return
                state["active"] = True
                vals = tree.item(state["iid"], "values")
                name = vals[0] if vals else state["iid"]
                w = min(tree.winfo_width(), 420)

                def draw(cv, name=name, w=w):
                    draw_round_rect(cv, 1, 1, w - 1, 31, 8,
                                    fill=SEL_BG, outline=ACCENT, width=1)
                    cv.create_text(14, 16, text=name, fill=TEXT,
                                   anchor="w",
                                   font=tkfont.Font(family=FONT, size=10,
                                                    weight="bold"))
                state["ghost"] = DragGhost(tree, w, 32, draw)
            state["ghost"].move(e.x_root, e.y_root, 30, 16)
            target = tree.identify_row(e.y)
            if target and target != state["iid"]:
                tree.move(state["iid"], "", tree.index(target))
                tree.selection_set(state["iid"])

        def release(e):
            if state.get("ghost"):
                state["ghost"].destroy()
            if state.get("active"):
                # 跨组：拖到分组 chip 上
                idx = int(state["iid"])
                if not self.drop_on_group(which, idx, e.x_root, e.y_root):
                    order = [int(c) for c in tree.get_children()]
                    self.channel_reorder(which, order)
            state.clear()
        tree.bind("<ButtonPress-1>", press, add="+")
        tree.bind("<B1-Motion>", motion, add="+")
        tree.bind("<ButtonRelease-1>", release, add="+")

    # ---------- 统计 ----------
    def update_stats(self):
        if not getattr(self, "stat_cards", None):
            return
        if self.current_tab == "play":
            items = self.items
            vals = {"total": len(items),
                    "ok": sum(1 for i in items if i["status"] == "ok"),
                    "fail": sum(1 for i in items if i["status"] == "fail"),
                    "logo": sum(1 for i in items if i.get("tvg_logo")),
                    "nologo": sum(1 for i in items if not i.get("tvg_logo"))}
            active = self.play_stat_filter
        else:
            chans = self.library["channels"]
            vals = {"total": len(chans),
                    "logo": sum(1 for c in chans if c.get("logo")),
                    "nologo": sum(1 for c in chans if not c.get("logo"))}
            active = self.lib_stat_filter
        for key, card in self.stat_cards.items():
            if key in vals:
                card.config(text=str(vals[key]))
            card.set_active(key == active)
        total = len(self.items)
        done = sum(1 for i in self.items if i["status"] in ("ok", "fail"))
        if hasattr(self, "progress"):
            self.progress["maximum"] = max(total, 1)
            self.progress["value"] = done

    # ---------- 频道列表 ----------
    def set_items(self, items, source):
        self.items = items
        present = {i.get("group") or "未分组" for i in items}
        self.play_group_order = [g for g in self.play_group_order
                                 if g in present] + \
            sorted(g for g in present if g not in self.play_group_order)
        self.play_chips.set_groups(
            ["全部分组"] + self._ordered_groups("play"))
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
        g = self.play_chips.get()
        if g and g != "全部分组" and (it.get("group") or "未分组") != g:
            return False
        st = self.play_status.get()
        if st != "全部" and STATUS_TEXT[it["status"]] != st:
            return False
        f = self.play_stat_filter
        if f == "ok" and it["status"] != "ok":
            return False
        if f == "fail" and it["status"] != "fail":
            return False
        if f == "logo" and not it.get("tvg_logo"):
            return False
        if f == "nologo" and it.get("tvg_logo"):
            return False
        return True

    _STATUS_FG = {"ok": OK_FG, "fail": FAIL_FG,
                  "testing": TESTING_FG, "pending": MUTED}

    def refresh_play(self):
        if not hasattr(self, "play_tree"):
            return
        if hasattr(self, "play_chips"):
            cur = self.play_chips.value
            self.play_chips.set_groups(
                ["全部分组"] + self._ordered_groups("play"))
            self.play_chips.value = cur if cur in \
                self.play_chips.buttons else "全部分组"
            self.play_chips._paint()
        entries = []
        self.play_tree.delete(*self.play_tree.get_children())
        for i, it in enumerate(self.items):
            if not self._play_visible(it):
                continue
            badge = STATUS_TEXT[it["status"]]
            if it.get("resp_ms"):
                badge += f" · {it['resp_ms']}ms"
            entries.append({"idx": i, "name": it["name"],
                            "group": it.get("group", ""),
                            "sub": it.get("group", "") or "未分组",
                            "badge": badge,
                            "badge_fg": self._STATUS_FG[it["status"]],
                            "logo": it.get("tvg_logo", "")})
            img = self.logo_image(it.get("tvg_logo", ""), it["name"],
                                  56, 30)
            self.play_tree.insert(
                "", "end", iid=str(i), image=img or "",
                text="" if img else (it["name"][:1] or "?"),
                tags=(it["status"],),
                values=(it["name"], it.get("group", ""),
                        STATUS_TEXT[it["status"]], it.get("format", ""),
                        it.get("resp_ms", ""), it["url"]))
        self.play_wall.render(entries)
        self.update_stats()

    def _update_row(self, i):
        it = self.items[i]
        badge = STATUS_TEXT[it["status"]]
        if it.get("resp_ms"):
            badge += f" · {it['resp_ms']}ms"
        self.play_wall.update_badge(i, badge,
                                    self._STATUS_FG[it["status"]])
        if self.play_tree.exists(str(i)):
            self.play_tree.item(str(i), tags=(it["status"],),
                                values=(it["name"], it.get("group", ""),
                                        STATUS_TEXT[it["status"]],
                                        it.get("format", ""),
                                        it.get("resp_ms", ""), it["url"]))

    def _play_selected_idxs(self):
        if self.play_wall.selected:
            return sorted(self.play_wall.selected)
        return [int(s) for s in self.play_tree.selection()]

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
        idxs = self._play_selected_idxs()
        if not idxs:
            messagebox.showinfo("提示", "请先选择一个频道")
            return
        it = self.items[idxs[0]]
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
        idxs = sorted(self._play_selected_idxs(), reverse=True)
        if not idxs:
            messagebox.showinfo("提示", "请先选择要删除的频道")
            return
        if messagebox.askyesno("确认", f"删除选中的 {len(idxs)} 个频道?"):
            for i in idxs:
                if 0 <= i < len(self.items):
                    del self.items[i]
            self.play_wall.selected = set()
            self.refresh_play()

    def delete_failed(self):
        fails = [i for i in self.items if i["status"] == "fail"]
        if fails and messagebox.askyesno("确认", f"删除 {len(fails)} 个失效频道?"):
            self.items = [i for i in self.items if i["status"] != "fail"]
            self.play_wall.selected = set()
            self.refresh_play()

    def clear_all(self):
        if not self.testing and self.items and \
                messagebox.askyesno("确认", "清空播放列表?"):
            self.items = []
            self.play_wall.selected = set()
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
    def show_detail(self, event=None, idx=None):
        if idx is None:
            sel = self.play_tree.selection()
            if not sel:
                return
            idx = int(sel[0])
        it = self.items[idx]
        dlg = tk.Toplevel(self.root)
        apply_dark_titlebar(dlg)
        dlg.title(f"频道详情 - {it['name']}")
        dlg.geometry("760x640")
        dlg.configure(bg=BG)
        dlg.transient(self.root)
        dlg.grab_set()
        img = self.logo_image(it.get("tvg_logo", ""), it["name"], 132, 66)
        head = self.rounded_box(dlg)
        lbl = tk.Label(head, image=img or "",
                       text="" if img else (it["name"][:1] or "?"),
                       bg=LOGO_BG, fg=MUTED, font=(FONT, 20, "bold"))
        lbl.image = img
        lbl.pack(side="left", padx=14, pady=10)
        tk.Label(head, text=it["name"], bg=BG_PANEL, fg=TEXT,
                 font=(FONT, 14, "bold")).pack(side="left", pady=10)

        inner = self.rounded_box(dlg)
        entries = {}
        rows = [("name", "频道名称"), ("tvg_id", "tvg-id"),
                ("tvg_name", "tvg-name"), ("tvg_logo", "台标"),
                ("group", "分组"), ("url", "播放地址")]
        for r, (key, label) in enumerate(rows):
            tk.Label(inner, text=label, width=12, bg=BG_PANEL, fg=MUTED,
                     font=(FONT, 10)).grid(row=r, column=0, sticky="w", pady=5)
            if key == "group":
                ent = RoundedCombobox(inner, width=64,
                                      values=self._ordered_groups("play"))
            else:
                ent = self.entry(inner, width=64)
            ent.insert(0, it.get(key, ""))
            ent.grid(row=r, column=1, sticky="we", pady=5, padx=6)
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
            if it.get("group") and it["group"] not in \
                    self._ordered_groups("play"):
                self.play_group_order = \
                    self._ordered_groups("play") + [it["group"]]
            self.play_chips.set_groups(
                ["全部分组"] + self._ordered_groups("play"))
            self.refresh_play()
            messagebox.showinfo("已保存", "频道信息已更新", parent=dlg)

        bot = tk.Frame(dlg, bg=BG)
        bot.pack(fill="x", padx=14, pady=12)
        self.btn(bot, "保存修改", save, True).pack(side="left", padx=4)
        self.btn(bot, "PotPlayer 播放",
                 lambda: self._play(it["url"], it["name"])).pack(side="left", padx=4)
        self.btn(bot, "关闭", dlg.destroy).pack(side="right", padx=4)

    # ---------- 频道库 ----------
    def refresh_lib(self):
        if not hasattr(self, "lib_tree"):
            return
        channels = self.library["channels"]
        self.lib_chips.set_groups(
            ["全部分组"] + self._ordered_groups("lib"))
        cur = self.lib_chips.get()
        q = self.lib_search.get().strip().lower()
        entries = []
        self.lib_tree.delete(*self.lib_tree.get_children())
        for i, c in enumerate(channels):
            if cur != "全部分组" and (c.get("group") or "未分组") != cur:
                continue
            if q and q not in c["name"].lower() and not any(
                    q in a.lower() for a in c.get("aliases", [])):
                continue
            if self.lib_stat_filter == "logo" and not c.get("logo"):
                continue
            if self.lib_stat_filter == "nologo" and c.get("logo"):
                continue
            region = "大陆" if c.get("region") == "land" else "非大陆"
            entries.append({"idx": i, "name": c["name"],
                            "group": c.get("group", ""),
                            "sub": c.get("group", "") or "未分组",
                            "badge": f"{region} · 别名{len(c.get('aliases', []))}",
                            "badge_fg": ACCENT if region == "大陆" else MUTED,
                            "logo": c.get("logo", "")})
            img = self.logo_image(c.get("logo", ""), c["name"], 56, 30)
            self.lib_tree.insert(
                "", "end", iid=str(i), image=img or "",
                text="" if img else (c["name"][:1] or "?"),
                values=(c["name"], c.get("group", ""), region,
                        len(c.get("aliases", [])),
                        "、".join(c.get("aliases", [])[:8]),
                        c.get("logo", "")))
        self.lib_wall.render(entries)
        with_logo = sum(1 for c in channels if c.get("logo"))
        self.lib_stats.config(
            text=f"共 {len(channels)} 频道 · 显示 {len(entries)} · "
                 f"有台标 {with_logo}")
        self.update_stats()

    def _lib_selected_idxs(self):
        if self.lib_wall.selected:
            return sorted(self.lib_wall.selected)
        return [int(s) for s in self.lib_tree.selection()]

    def edit_lib_selected(self):
        idxs = self._lib_selected_idxs()
        if not idxs:
            messagebox.showinfo("提示", "请先选择一个频道")
            return
        self.edit_lib_channel(idxs[0])

    def edit_lib_channel(self, idx):
        is_new = idx is None
        c = {"name": "", "group": "06·港澳", "aliases": [],
             "logo": "", "tvg_id": "", "tvg_name": "",
             "region": "out"} if is_new \
            else dict(self.library["channels"][idx])
        dlg = tk.Toplevel(self.root)
        apply_dark_titlebar(dlg)
        dlg.title("新增频道" if is_new else f"编辑频道 - {c['name']}")
        dlg.geometry("680x560")
        dlg.configure(bg=BG)
        dlg.transient(self.root)
        dlg.grab_set()
        img = self.logo_image(c.get("logo", ""), c.get("name", ""), 132, 66)
        head = self.rounded_box(dlg)
        lbl = tk.Label(head, image=img or "",
                       text="" if img else (c.get("name", "?")[:1] or "?"),
                       bg=LOGO_BG, fg=MUTED, font=(FONT, 20, "bold"))
        lbl.image = img
        lbl.pack(side="left", padx=14, pady=10)
        tk.Label(head, text=c.get("name") or "新增频道", bg=BG_PANEL,
                 fg=TEXT, font=(FONT, 14, "bold")).pack(side="left", pady=10)
        inner = self.rounded_box(dlg, expand=True)
        entries = {}
        rows = [("name", "频道名称", c.get("name", "")),
                ("group", "分组", c.get("group", "")),
                ("tvg_id", "tvg-id", c.get("tvg_id", "")),
                ("tvg_name", "tvg-name", c.get("tvg_name", "")),
                ("logo", "台标(在线地址)", c.get("logo", "")),
                ("aliases", "别名(逗号分隔)",
                 ",".join(c.get("aliases", [])))]
        for r, (key, label, value) in enumerate(rows):
            tk.Label(inner, text=label, width=16, bg=BG_PANEL, fg=MUTED,
                     font=(FONT, 10)).grid(row=r, column=0, sticky="w", pady=6)
            if key == "group":
                ent = RoundedCombobox(inner, width=52,
                                      values=self._ordered_groups("lib"))
            else:
                ent = self.entry(inner, width=52)
            ent.insert(0, value)
            ent.grid(row=r, column=1, sticky="we", pady=6, padx=6)
            entries[key] = ent
        inner.columnconfigure(1, weight=1)
        tk.Label(inner, text="区域", width=16, bg=BG_PANEL, fg=MUTED,
                 font=(FONT, 10)).grid(row=len(rows), column=0,
                                       sticky="w", pady=6)
        region_var = tk.StringVar(
            value="大陆(land)" if c.get("region") == "land" else "非大陆(out)")
        ttk.Combobox(inner, textvariable=region_var, state="readonly",
                     values=["大陆(land)", "非大陆(out)"],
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
                     tvg_name=entries["tvg_name"].get().strip(),
                     logo=entries["logo"].get().strip(),
                     aliases=[a.strip() for a in
                              entries["aliases"].get().replace("，", ",").split(",")
                              if a.strip()],
                     region="land" if region_var.get().startswith("大陆")
                     else "out")
            if c["group"] not in self._ordered_groups("lib"):
                self.library["group_order"] = \
                    self._ordered_groups("lib") + [c["group"]]
            if is_new:
                self.library["channels"].append(c)
            else:
                self.library["channels"][idx] = c
            save_library(self.library)  # 写回 data/channels.json
            self.refresh_lib()
            dlg.destroy()
        bot = tk.Frame(dlg, bg=BG)
        bot.pack(fill="x", padx=14, pady=(0, 14))
        self.btn(bot, "保存", save, True).pack(side="left", padx=4)
        self.btn(bot, "取消", dlg.destroy).pack(side="right", padx=4)

    def delete_lib_selected(self):
        idxs = sorted(self._lib_selected_idxs(), reverse=True)
        if not idxs:
            messagebox.showinfo("提示", "请先选择要删除的频道")
            return
        if messagebox.askyesno("确认", f"从频道库删除 {len(idxs)} 个频道?"):
            for i in idxs:
                if 0 <= i < len(self.library["channels"]):
                    del self.library["channels"][i]
            self.lib_wall.selected = set()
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
        migrate_library_groups(lib)  # 导入旧库同样改新分组名
        self.library = lib
        save_library(self.library)
        self.refresh_lib()

    def export_library(self, fmt):
        channels = self.library["channels"]
        path = None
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
