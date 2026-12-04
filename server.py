#!/usr/bin/env python3
import os
import stat
import re
import sys
import json
import time
import hmac
import random
import shutil
import hashlib
import secrets
import sqlite3
import zipfile
import argparse
import mimetypes
import threading
import subprocess
import urllib.parse
import xml.etree.ElementTree as ET
from collections import Counter
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from http.cookies import SimpleCookie

APP_DIR = os.path.dirname(os.path.abspath(__file__))
BIN_DIR = os.path.join(APP_DIR, "bin")
STATIC_DIR = os.path.join(APP_DIR, "static")

def find_bin(*names):
    for name in names:
        local = os.path.join(BIN_DIR, name)
        if os.path.isfile(local) and os.access(local, os.X_OK):
            return local
        found = shutil.which(name)
        if found:
            return found
        for prefix in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"):
            cand = os.path.join(prefix, name)
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
    return None

FFMPEG = find_bin("ffmpeg")
FFPROBE = find_bin("ffprobe")
IMAGEMAGICK = find_bin("magick", "convert")
UNRAR = find_bin("unrar")
SEVENZ = find_bin("7z", "7zz")

IMG_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".tif", ".tiff", ".psd", ".svg"}
RAW_EXTS = {".dng", ".arw", ".cr2", ".cr3", ".nef", ".raf", ".orf", ".rw2"}
VID_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".wmv", ".3gp", ".flv"}
AUD_EXTS = {".mp3", ".m4a", ".wav", ".flac", ".aac", ".ogg", ".wma"}
DOC_EXTS = {".md", ".txt", ".rtf", ".docx", ".xlsx", ".csv", ".json", ".xml", ".yml", ".yaml", ".log", ".asc", ".key", ".pem", ".sol", ".js", ".py", ".sh", ".html", ".htm", ".css"}
ARC_EXTS = {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".apkg", ".mzp"}

def parse_args():
    p = argparse.ArgumentParser(description="FileDeck — mobile-first swipe triage for local and NAS folders")
    p.add_argument("--root", default=os.environ.get("FILEDECK_ROOT"), help="Directory to triage (overrides config.json)")
    p.add_argument("--host", default=os.environ.get("FILEDECK_HOST"), help="Bind host (default: 127.0.0.1)")
    p.add_argument("--port", type=int, default=int(os.environ["FILEDECK_PORT"]) if os.environ.get("FILEDECK_PORT") else None, help="Bind port (default: 8787)")
    p.add_argument("--data-dir", default=os.environ.get("FILEDECK_DATA_DIR") or os.path.join(APP_DIR, "data"), help="Directory for SQLite state, caches, and config.json")
    p.add_argument("--config", default=os.environ.get("FILEDECK_CONFIG"), help="Path to config.json (default: <data-dir>/config.json)")
    p.add_argument("--pin", default=os.environ.get("FILEDECK_PIN"), help="6-digit PIN override")
    p.add_argument("--title", default=os.environ.get("FILEDECK_TITLE"), help="Custom app title (default: FileDeck)")
    p.add_argument("--clear-cache", action="store_true", help="Clear thumbnail and video clip caches before starting")
    return p.parse_args()

ARGS = parse_args()
DATA_DIR = os.path.abspath(ARGS.data_dir)
THUMB_DIR = os.path.join(DATA_DIR, "thumb_cache")
CLIP_DIR = os.path.join(DATA_DIR, "clip_cache")
CONFIG_PATH = os.path.abspath(ARGS.config) if ARGS.config else os.path.join(DATA_DIR, "config.json")
DB_PATH = os.path.join(DATA_DIR, "state.db")

os.makedirs(DATA_DIR, exist_ok=True)
if ARGS.clear_cache:
    shutil.rmtree(THUMB_DIR, ignore_errors=True)
    shutil.rmtree(CLIP_DIR, ignore_errors=True)
os.makedirs(THUMB_DIR, exist_ok=True)
os.makedirs(CLIP_DIR, exist_ok=True)

MAX_CACHE_BYTES = 500 * 1024 * 1024
LOGIN_ATTEMPTS = {}
LOGIN_LOCK = threading.Lock()
MAX_LOGIN_FAILS = 5
LOGIN_WINDOW_SEC = 60

def check_login_rate_limit(ip):
    now = time.time()
    with LOGIN_LOCK:
        fails = [t for t in LOGIN_ATTEMPTS.get(ip, []) if now - t < LOGIN_WINDOW_SEC]
        LOGIN_ATTEMPTS[ip] = fails
        if len(fails) >= MAX_LOGIN_FAILS:
            retry = int(LOGIN_WINDOW_SEC - (now - fails[0])) + 1
            return max(1, retry)
        return 0

def record_login_fail(ip):
    with LOGIN_LOCK:
        LOGIN_ATTEMPTS.setdefault(ip, []).append(time.time())

def clear_login_fails(ip):
    with LOGIN_LOCK:
        LOGIN_ATTEMPTS.pop(ip, None)

def prune_cache_dirs(max_bytes):
    if not max_bytes or max_bytes <= 0:
        return
    entries = []
    total = 0
    for d in (THUMB_DIR, CLIP_DIR):
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                        if stat.S_ISREG(st.st_mode):
                            entries.append((st.st_mtime, st.st_size, e.path))
                            total += st.st_size
                    except OSError:
                        continue
        except OSError:
            continue
    if total <= max_bytes:
        return
    entries.sort()
    target = int(max_bytes * 0.8)
    for _, sz, fp in entries:
        if total <= target:
            break
        try:
            os.remove(fp)
            total -= sz
        except OSError:
            pass

def load_or_create_config():
    if os.path.isfile(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    else:
        cfg = {
            "title": "FileDeck",
            "root": "",
            "trash_dir": "_FILEDECK_TRASH",
            "host": "127.0.0.1",
            "port": 8787,
            "pin": f"{secrets.randbelow(900000) + 100000}",
            "secret": secrets.token_hex(32),
            "default_scope": "",
            "exclude": [],
            "skip_files": [".DS_Store", "Thumbs.db"],
            "skip_dirs": ["@eaDir", "#recycle", "__MACOSX", ".git"],
            "max_cache_mb": 500,
            "scopes": [],
            "destinations": {},
        }
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        try:
            os.chmod(CONFIG_PATH, 0o600)
        except OSError:
            pass
    changed = False
    if not cfg.get("secret"):
        cfg["secret"] = secrets.token_hex(32)
        changed = True
    if not cfg.get("pin"):
        cfg["pin"] = f"{secrets.randbelow(900000) + 100000}"
        changed = True
    if changed and os.path.isfile(CONFIG_PATH):
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    return cfg

CONFIG = load_or_create_config()

APP_TITLE = ARGS.title or CONFIG.get("title") or "FileDeck"
INBOX_ROOT = os.path.abspath(os.path.expanduser(ARGS.root or CONFIG.get("root") or ""))
if not (ARGS.root or CONFIG.get("root")):
    sys.stderr.write(
        "Error: No root directory configured.\n"
        "Pass --root /path/to/folder, set FILEDECK_ROOT, or set \"root\" in "
        f"{CONFIG_PATH}\n"
    )
    sys.exit(2)
if not os.path.isdir(INBOX_ROOT):
    sys.stderr.write(f"Error: Root directory does not exist: {INBOX_ROOT}\n")
    sys.exit(2)

TRASH_DIR_NAME = CONFIG.get("trash_dir") or "_FILEDECK_TRASH"
TRASH_ROOT = os.path.abspath(os.path.expanduser(TRASH_DIR_NAME)) if os.path.isabs(TRASH_DIR_NAME) else os.path.join(INBOX_ROOT, TRASH_DIR_NAME)
TRASH_TOP_NAME = os.path.basename(TRASH_ROOT) if os.path.dirname(os.path.abspath(TRASH_ROOT)) == os.path.abspath(INBOX_ROOT) else ""

EXCLUDED_TOP = {
    "@eaDir",
    "#recycle",
    ".DS_Store",
}
if TRASH_TOP_NAME:
    EXCLUDED_TOP.add(TRASH_TOP_NAME)
for name in CONFIG.get("exclude") or []:
    if name:
        EXCLUDED_TOP.add(str(name).strip("/"))

SKIP_FILES = set(CONFIG.get("skip_files") or [".DS_Store", "Thumbs.db"])
SKIP_DIRS = set(CONFIG.get("skip_dirs") or ["@eaDir", "#recycle", "__MACOSX", ".git"])
ARCHIVE_DESTS = CONFIG.get("destinations") or {}
PRESET_SCOPES = CONFIG.get("scopes") or []
DEFAULT_SCOPE = (CONFIG.get("default_scope") or "").strip("/")
MAX_CACHE_BYTES = int(CONFIG.get("max_cache_mb", 500)) * 1024 * 1024

if ARGS.pin:
    CONFIG["pin"] = str(ARGS.pin)
if ARGS.host:
    CONFIG["host"] = ARGS.host
if ARGS.port:
    CONFIG["port"] = ARGS.port

os.makedirs(TRASH_ROOT, exist_ok=True)
SESSION_TOKEN = hmac.new(CONFIG["secret"].encode(), b"filedeck-v1", hashlib.sha256).hexdigest()

DB_LOCK = threading.Lock()

def init_db():
    con = sqlite3.connect(DB_PATH)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("""
        CREATE TABLE IF NOT EXISTS decisions (
            rel_path TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            size INTEGER DEFAULT 0,
            moved_to TEXT DEFAULT '',
            updated_at REAL NOT NULL
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id TEXT NOT NULL,
            action TEXT NOT NULL,
            rel_path TEXT NOT NULL,
            prev_status TEXT,
            src_abs TEXT,
            dst_abs TEXT,
            size INTEGER DEFAULT 0,
            created_at REAL NOT NULL
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS stats_meta (
            key TEXT PRIMARY KEY,
            val INTEGER DEFAULT 0
        )
    """)
    con.commit()
    con.close()

init_db()

def get_db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con

INBOX_REAL = os.path.realpath(INBOX_ROOT)
TRASH_REAL = os.path.realpath(TRASH_ROOT)

def get_active_scopes():
    if PRESET_SCOPES:
        return [s for s in PRESET_SCOPES if not s.get("id") or os.path.isdir(os.path.join(INBOX_REAL, s["id"]))]
    scopes = [{"id": "", "label": "All Files"}]
    try:
        entries = sorted(os.scandir(INBOX_REAL), key=lambda e: e.name.lower())
        for entry in entries:
            name = entry.name
            if name in EXCLUDED_TOP or name in SKIP_DIRS or name.startswith(".") or name.startswith("@"):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    scopes.append({"id": name, "label": name})
            except OSError:
                continue
    except OSError:
        pass
    return scopes

def safe_inbox_path(rel_path):
    rel_path = (rel_path or "").lstrip("/")
    cand = os.path.realpath(os.path.join(INBOX_REAL, rel_path))
    if cand != INBOX_REAL and not cand.startswith(INBOX_REAL + os.sep):
        raise ValueError("Path escapes root directory")
    top = rel_path.split("/")[0] if rel_path else ""
    if top in EXCLUDED_TOP and top != TRASH_TOP_NAME:
        raise ValueError("Excluded path")
    return cand

def safe_trash_path(rel_path):
    rel_path = (rel_path or "").lstrip("/")
    cand = os.path.realpath(os.path.join(TRASH_REAL, rel_path))
    if not cand.startswith(TRASH_REAL + os.sep):
        raise ValueError("Path escapes trash root")
    return cand

def safe_dest_dir(dest_root, subfolder=""):
    root_real = os.path.realpath(os.path.expanduser(dest_root))
    sub = (subfolder or "").strip().strip("/")
    if not sub:
        return root_real
    parts = [p for p in sub.replace("\\", "/").split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError("Invalid subfolder path")
    cand = os.path.realpath(os.path.join(root_real, *parts))
    if cand != root_real and not cand.startswith(root_real + os.sep):
        raise ValueError("Subfolder escapes destination root")
    return cand

def unique_path(dst):
    if not os.path.exists(dst):
        return dst
    base, ext = os.path.splitext(dst)
    i = 2
    while True:
        c = f"{base}_{i}{ext}"
        if not os.path.exists(c):
            return c
        i += 1

def classify_kind(ext):
    ext = ext.lower()
    if ext in IMG_EXTS or ext in RAW_EXTS:
        return "image"
    if ext in VID_EXTS:
        return "video"
    if ext in AUD_EXTS:
        return "audio"
    if ext == ".pdf":
        return "pdf"
    if ext == ".epub":
        return "epub"
    if ext == ".3dm":
        return "model3d"
    if ext in DOC_EXTS:
        return "doc"
    if ext in ARC_EXTS:
        return "archive"
    return "other"

ROOT_SCAN_TS = 0.0
ROOT_SCAN_ITEMS = None
SCAN_LOCK = threading.Lock()
SCAN_BUILD_LOCK = threading.Lock()
SCAN_TTL = 600.0

def invalidate_cache():
    global ROOT_SCAN_TS, ROOT_SCAN_ITEMS
    with SCAN_LOCK:
        ROOT_SCAN_TS = 0.0
        ROOT_SCAN_ITEMS = None

def cache_remove_paths(rel_paths):
    global ROOT_SCAN_ITEMS
    if not rel_paths:
        return
    rm = set(rel_paths)
    with SCAN_LOCK:
        if ROOT_SCAN_ITEMS is not None:
            ROOT_SCAN_ITEMS = [it for it in ROOT_SCAN_ITEMS if it["rel_path"] not in rm]

def cache_add_paths(rel_paths):
    global ROOT_SCAN_ITEMS
    if not rel_paths:
        return
    added = []
    for rel_p in rel_paths:
        rel_p = (rel_p or "").strip("/")
        if not rel_p:
            continue
        try:
            full = safe_inbox_path(rel_p)
            st = os.lstat(full)
        except Exception:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        rel_dir = os.path.dirname(rel_p)
        f = os.path.basename(rel_p)
        ext = os.path.splitext(f)[1].lower()
        added.append({
            "rel_path": rel_p,
            "name": f,
            "folder": rel_dir,
            "ext": ext,
            "kind": classify_kind(ext),
            "size": st.st_size,
            "mtime": int(st.st_mtime),
        })
    if added:
        with SCAN_LOCK:
            if ROOT_SCAN_ITEMS is not None:
                existing = {it["rel_path"] for it in ROOT_SCAN_ITEMS}
                for it in added:
                    if it["rel_path"] not in existing:
                        ROOT_SCAN_ITEMS.append(it)

def _walk_inbox_fast():
    items = []
    stack = [(INBOX_REAL, "", True)]
    while stack:
        abs_dir, rel_dir, is_root = stack.pop()
        try:
            it_dir = os.scandir(abs_dir)
        except OSError:
            continue
        with it_dir:
            for entry in it_dir:
                name = entry.name
                if name.startswith("@") or name.startswith("._"):
                    continue
                if is_root and name in EXCLUDED_TOP:
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                mode = st.st_mode
                if stat.S_ISDIR(mode):
                    if name in SKIP_DIRS:
                        continue
                    sub_rel = f"{rel_dir}/{name}" if rel_dir else name
                    stack.append((entry.path, sub_rel, False))
                elif stat.S_ISREG(mode):
                    if name in SKIP_FILES:
                        continue
                    ext = os.path.splitext(name)[1].lower()
                    rel_p = f"{rel_dir}/{name}" if rel_dir else name
                    items.append({
                        "rel_path": rel_p,
                        "name": name,
                        "folder": rel_dir,
                        "ext": ext,
                        "kind": classify_kind(ext),
                        "size": st.st_size,
                        "mtime": int(st.st_mtime),
                    })
    return items

def _get_root_items():
    global ROOT_SCAN_TS, ROOT_SCAN_ITEMS
    now = time.time()
    with SCAN_LOCK:
        if ROOT_SCAN_ITEMS is not None and (now - ROOT_SCAN_TS) < SCAN_TTL:
            return ROOT_SCAN_ITEMS
    with SCAN_BUILD_LOCK:
        now = time.time()
        with SCAN_LOCK:
            if ROOT_SCAN_ITEMS is not None and (now - ROOT_SCAN_TS) < SCAN_TTL:
                return ROOT_SCAN_ITEMS
        t0 = time.time()
        items = _walk_inbox_fast()
        with SCAN_LOCK:
            ROOT_SCAN_ITEMS = items
            ROOT_SCAN_TS = time.time()
        print(f"Inbox scan complete: {len(items)} files in {time.time()-t0:.2f}s", flush=True)
        return items

def scan_scope(scope_rel):
    scope_rel = (scope_rel or "").strip("/")
    root_items = _get_root_items()
    if not scope_rel:
        return root_items
    prefix = scope_rel + "/"
    return [it for it in root_items if it["rel_path"].startswith(prefix)]

def probe_video(abs_path):
    if not FFPROBE:
        return {}
    try:
        res = subprocess.run(
            [FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", abs_path],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10, text=True
        )
        if res.returncode != 0:
            return {}
        data = json.loads(res.stdout)
        dur = float(data.get("format", {}).get("duration") or 0)
        vcodec, acodec, w, h = "", "", 0, 0
        for s in data.get("streams", []):
            if s.get("codec_type") == "video" and not vcodec:
                vcodec = s.get("codec_name", "")
                w = int(s.get("width") or 0)
                h = int(s.get("height") or 0)
            elif s.get("codec_type") == "audio" and not acodec:
                acodec = s.get("codec_name", "")
        return {"duration": dur, "vcodec": vcodec, "acodec": acodec, "width": w, "height": h}
    except Exception:
        return {}

def make_video_storyboard(abs_path, out_jpg):
    if not FFMPEG:
        return None
    info = probe_video(abs_path)
    dur = info.get("duration") or 0
    tmp_dir = out_jpg + ".parts"
    os.makedirs(tmp_dir, exist_ok=True)
    frames = []
    try:
        if dur >= 8:
            stamps = [dur * 0.08, dur * 0.32, dur * 0.58, dur * 0.82]
        elif dur >= 2:
            stamps = [dur * 0.15, dur * 0.5, dur * 0.8, dur * 0.9]
        else:
            stamps = [0.0]

        for i, ts in enumerate(stamps):
            fp = os.path.join(tmp_dir, f"f{i}.jpg")
            cmd = [
                FFMPEG, "-y", "-ss", f"{ts:.2f}", "-i", abs_path,
                "-frames:v", "1", "-update", "1", "-vf", "scale='min(540,iw)':-2", "-q:v", "4", fp
            ]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=12)
            if os.path.isfile(fp) and os.path.getsize(fp) > 0:
                frames.append(fp)

        if not frames:
            fp = os.path.join(tmp_dir, "f0.jpg")
            subprocess.run(
                [FFMPEG, "-y", "-i", abs_path, "-frames:v", "1", "-update", "1", "-vf", "scale='min(960,iw)':-2", "-q:v", "4", fp],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15
            )
            if os.path.isfile(fp) and os.path.getsize(fp) > 0:
                frames.append(fp)

        if not frames:
            return None

        tmp_out = out_jpg + ".tmp.jpg"
        if len(frames) == 4 and IMAGEMAGICK:
            cmd = [
                IMAGEMAGICK,
                "(", frames[0], frames[1], "+append", ")",
                "(", frames[2], frames[3], "+append", ")",
                "-background", "#0c0c0d", "-append", "-quality", "84", tmp_out
            ]
            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            if res.returncode == 0 and os.path.isfile(tmp_out) and os.path.getsize(tmp_out) > 0:
                os.replace(tmp_out, out_jpg)
                return out_jpg
        os.replace(frames[0], out_jpg)
        return out_jpg
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

CLIP_LOCK = threading.Lock()

def get_or_make_video_clip(abs_path):
    st = os.stat(abs_path)
    ext = os.path.splitext(abs_path)[1].lower()
    info = probe_video(abs_path)
    if ext in (".mp4", ".m4v") and info.get("vcodec") == "h264" and info.get("acodec") in ("", "aac", "mp3"):
        return abs_path

    if not FFMPEG:
        return abs_path if ext in (".mp4", ".m4v", ".mov", ".webm") else None
    key = hashlib.sha1(f"clip:{abs_path}:{st.st_size}:{int(st.st_mtime)}".encode()).hexdigest()
    clip = os.path.join(CLIP_DIR, f"{key}.mp4")
    if os.path.isfile(clip) and os.path.getsize(clip) > 1000:
        return clip

    with CLIP_LOCK:
        if os.path.isfile(clip) and os.path.getsize(clip) > 1000:
            return clip
        dur = info.get("duration") or 0
        start = dur * 0.1 if dur > 30 else 0
        tmp = clip + ".tmp.mp4"
        cmd = [
            FFMPEG, "-y", "-ss", f"{start:.2f}", "-i", abs_path,
            "-t", "20",
            "-vf", "scale='min(720,iw)':-2,format=yuv420p",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "27",
            "-c:a", "aac", "-b:a", "96k", "-ac", "2",
            "-movflags", "+faststart", tmp
        ]
        try:
            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)
            if res.returncode == 0 and os.path.isfile(tmp) and os.path.getsize(tmp) > 1000:
                os.replace(tmp, clip)
                return clip
        except Exception:
            pass
        finally:
            if os.path.isfile(tmp):
                try: os.remove(tmp)
                except OSError: pass
    return None

def extract_epub_cover(abs_path, out_jpg):
    try:
        with zipfile.ZipFile(abs_path) as z:
            imgs = [n for n in z.namelist() if os.path.splitext(n)[1].lower() in (".jpg", ".jpeg", ".png", ".webp")]
            if not imgs:
                return None
            covers = [n for n in imgs if "cover" in n.lower()]
            pick = covers[0] if covers else max(imgs, key=lambda n: z.getinfo(n).file_size)
            raw = z.read(pick)
            tmp_in = out_jpg + ".in" + os.path.splitext(pick)[1].lower()
            tmp_out = out_jpg + ".tmp.jpg"
            with open(tmp_in, "wb") as f:
                f.write(raw)
            try:
                if IMAGEMAGICK:
                    subprocess.run([IMAGEMAGICK, tmp_in, "-resize", "900x1200>", "-quality", "82", tmp_out],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
                    if os.path.isfile(tmp_out) and os.path.getsize(tmp_out) > 0:
                        os.replace(tmp_out, out_jpg)
                        return out_jpg
                elif os.path.splitext(pick)[1].lower() in (".jpg", ".jpeg"):
                    os.replace(tmp_in, out_jpg)
                    return out_jpg
            finally:
                for p in (tmp_in, tmp_out):
                    if os.path.isfile(p):
                        try: os.remove(p)
                        except OSError: pass
    except Exception:
        pass
    return None

def extract_3dm_preview(abs_path, out_jpg):
    try:
        with open(abs_path, "rb") as f:
            head = f.read(2 * 1024 * 1024)
        idx = head.find(b"\x89PNG\r\n\x1a\n")
        if idx >= 0:
            end = head.find(b"IEND", idx)
            if end > idx:
                png_data = head[idx:end+8]
                tmp_in = out_jpg + ".in.png"
                tmp_out = out_jpg + ".tmp.jpg"
                with open(tmp_in, "wb") as pf:
                    pf.write(png_data)
                try:
                    if IMAGEMAGICK:
                        subprocess.run([IMAGEMAGICK, tmp_in, "-quality", "85", tmp_out],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
                        if os.path.isfile(tmp_out) and os.path.getsize(tmp_out) > 0:
                            os.replace(tmp_out, out_jpg)
                            return out_jpg
                finally:
                    for p in (tmp_in, tmp_out):
                        if os.path.isfile(p):
                            try: os.remove(p)
                            except OSError: pass
    except Exception:
        pass
    return None

def get_or_make_thumbnail(abs_path, ext, kind):
    st = os.stat(abs_path)
    key = hashlib.sha1(f"v2:{abs_path}:{st.st_size}:{int(st.st_mtime)}".encode()).hexdigest()
    thumb = os.path.join(THUMB_DIR, f"{key}.jpg")
    if os.path.isfile(thumb) and os.path.getsize(thumb) > 0:
        return thumb

    if kind == "video":
        return make_video_storyboard(abs_path, thumb)
    if kind == "epub":
        return extract_epub_cover(abs_path, thumb)
    if kind == "model3d":
        return extract_3dm_preview(abs_path, thumb)

    if ext in {".jpg", ".jpeg", ".png", ".gif", ".webp"} and st.st_size < 900_000:
        return abs_path

    if IMAGEMAGICK:
        tmp = thumb + ".tmp.jpg"
        try:
            src_arg = f"{abs_path}[0]" if ext in {".psd", ".tif", ".tiff", ".gif"} else abs_path
            cmd = [
                IMAGEMAGICK, src_arg, "-auto-orient", "-resize", "1200x1200>",
                "-strip", "-quality", "82", tmp
            ]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            if os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
                os.replace(tmp, thumb)
                return thumb
        except Exception:
            pass
        finally:
            if os.path.isfile(tmp):
                try: os.remove(tmp)
                except OSError: pass

    if ext in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg"}:
        return abs_path
    return None

def strip_rtf(text):
    text = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: bytes.fromhex(m.group(1)).decode("cp1252", errors="replace"), text)
    text = re.sub(r"\\(par|line)\b\s?", "\n", text)
    text = re.sub(r"\\tab\b\s?", "\t", text)
    text = re.sub(r"\{\\\*?[^{}]*?(fonttbl|colortbl|stylesheet|expandedcolortbl|listtable)[^{}]*\}", "", text, flags=re.S)
    text = re.sub(r"\\[a-zA-Z]+-?\d*\s?", "", text)
    text = text.replace("{", "").replace("}", "")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()

def extract_docx_text(path, max_chars=24000):
    with zipfile.ZipFile(path) as z:
        xml_bytes = z.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    paras = []
    for p in root.iter():
        if p.tag.endswith("}p"):
            texts = [t.text for t in p.iter() if t.tag.endswith("}t") and t.text]
            if texts:
                paras.append("".join(texts))
            if sum(len(x) for x in paras) > max_chars:
                break
    return "\n\n".join(paras)

def extract_xlsx_preview(path, max_rows=60):
    lines = []
    with zipfile.ZipFile(path) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            sroot = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in sroot.iter():
                if si.tag.endswith("}si"):
                    shared.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t")))
        sheets = sorted(n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
        for idx, sh in enumerate(sheets[:3], 1):
            lines.append(f"=== Sheet {idx} ===")
            root = ET.fromstring(z.read(sh))
            rcnt = 0
            for row in root.iter():
                if not row.tag.endswith("}row"):
                    continue
                vals = []
                for c in row:
                    if not c.tag.endswith("}c"):
                        continue
                    ctype = c.attrib.get("t", "")
                    v = None
                    for ch in c:
                        if ch.tag.endswith("}v") and ch.text is not None:
                            v = ch.text
                        elif ch.tag.endswith("}is"):
                            v = "".join(t.text or "" for t in ch.iter() if t.tag.endswith("}t"))
                    if v is not None:
                        if ctype == "s":
                            try: v = shared[int(v)]
                            except Exception: pass
                        vals.append(v)
                if vals:
                    lines.append(" | ".join(vals))
                    rcnt += 1
                    if rcnt >= max_rows:
                        lines.append("... (truncated)")
                        break
    return "\n".join(lines)

def extract_zip_listing(path, max_entries=120):
    lines = []
    with zipfile.ZipFile(path) as z:
        infos = z.infolist()
        lines.append(f"Archive — {len(infos)} entries:\n")
        for info in infos[:max_entries]:
            sz = f"{info.file_size/1024:.1f} KB" if info.file_size < 1024*1024 else f"{info.file_size/(1024*1024):.1f} MB"
            lines.append(f"  {sz:>10s}  {info.filename}")
        if len(infos) > max_entries:
            lines.append(f"\n... (+{len(infos)-max_entries} more entries)")
    return "\n".join(lines)

def extract_rar_listing(path):
    if not UNRAR:
        return "RAR archive (install 'unrar' to inspect contents)"
    res = subprocess.run([UNRAR, "lb", path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=10, text=True)
    lines = [l for l in res.stdout.splitlines() if l.strip()]
    header = f"RAR archive — {len(lines)} entries:\n\n"
    return header + "\n".join(lines[:120]) + (f"\n\n... (+{len(lines)-120} more)" if len(lines) > 120 else "")

def extract_7z_listing(path):
    if not SEVENZ:
        return "Archive (install '7z' / p7zip to inspect contents)"
    res = subprocess.run([SEVENZ, "l", "-ba", path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=10, text=True)
    lines = [l for l in res.stdout.splitlines() if l.strip()]
    header = f"Archive — {len(lines)} entries:\n\n"
    return header + "\n".join(lines[:120]) + (f"\n\n... (+{len(lines)-120} more)" if len(lines) > 120 else "")

def extract_epub_text(path):
    lines = []
    with zipfile.ZipFile(path) as z:
        opf = next((n for n in z.namelist() if n.endswith(".opf")), None)
        if opf:
            root = ET.fromstring(z.read(opf))
            for el in root.iter():
                tag = el.tag.split("}")[-1].lower()
                if tag in ("title", "creator", "publisher", "date", "description") and el.text and el.text.strip():
                    lines.append(f"{tag.title()}: {el.text.strip()}")
        htmls = [n for n in z.namelist() if n.endswith((".xhtml", ".html", ".htm"))]
        lines.append(f"\n({len(htmls)} chapters/sections inside EPUB)")
    return "\n".join(lines) or "EPUB eBook"

def extract_text_preview(abs_path, ext):
    max_chars = 24000
    try:
        if ext == ".docx":
            txt = extract_docx_text(abs_path, max_chars)
        elif ext == ".xlsx":
            txt = extract_xlsx_preview(abs_path)
        elif ext in (".zip", ".apkg", ".mzp"):
            txt = extract_zip_listing(abs_path)
        elif ext == ".rar":
            txt = extract_rar_listing(abs_path)
        elif ext in (".7z", ".tar", ".gz", ".tgz"):
            txt = extract_7z_listing(abs_path)
        elif ext == ".epub":
            txt = extract_epub_text(abs_path)
        elif ext == ".rtf":
            with open(abs_path, "r", encoding="utf-8", errors="replace") as f:
                raw = f.read(120000)
            txt = strip_rtf(raw)
        else:
            with open(abs_path, "rb") as f:
                raw = f.read(48000)
            if b"\x00" in raw[:2048]:
                return {"text": "(Binary file — tap Open Raw to download/view)", "truncated": False}
            txt = raw.decode("utf-8", errors="replace")
        trunc = len(txt) > max_chars
        return {"text": txt[:max_chars], "truncated": trunc}
    except Exception as e:
        return {"text": f"(Could not preview: {e})", "truncated": False}

def cleanup_empty_parents(path, stop_dir):
    stop_real = os.path.realpath(stop_dir)
    cur = os.path.dirname(os.path.realpath(path))
    while cur.startswith(stop_real + os.sep):
        try:
            if not os.listdir(cur):
                os.rmdir(cur)
                cur = os.path.dirname(cur)
            else:
                break
        except OSError:
            break

class SwiperHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if args and str(args[1]).startswith(("4", "5")):
            sys.stderr.write(f"[{time.strftime('%H:%M:%S')}] {self.address_string()} {fmt % args}\n")

    def is_authed(self):
        c_hdr = self.headers.get("Cookie", "")
        if c_hdr:
            c = SimpleCookie()
            try:
                c.load(c_hdr)
                if "ls_sess" in c and hmac.compare_digest(c["ls_sess"].value, SESSION_TOKEN):
                    return True
            except Exception:
                pass
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        tok = qs.get("token", [""])[0]
        if tok and hmac.compare_digest(tok, SESSION_TOKEN):
            return True
        return False

    def send_json(self, obj, status=200, extra_headers=None):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def send_file_stream(self, path, content_type=None, cache_sec=0, head_only=False, sandbox=False):
        if not os.path.isfile(path):
            self.send_error(404)
            return
        sz = os.path.getsize(path)
        ctype = content_type or mimetypes.guess_type(path)[0] or "application/octet-stream"
        rng = self.headers.get("Range")
        start, end = 0, sz - 1
        status = 200
        if rng and rng.startswith("bytes="):
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                s_str, e_str = m.groups()
                if s_str:
                    start = int(s_str)
                if e_str:
                    end = min(int(e_str), sz - 1)
                if start >= sz:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{sz}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206

        length = max(0, end - start + 1)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        if sandbox:
            self.send_header("Content-Security-Policy", "sandbox")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{sz}")
        if cache_sec > 0:
            self.send_header("Cache-Control", f"private, max-age={cache_sec}")
        else:
            self.send_header("Cache-Control", "no-store")
        self.end_headers()

        if head_only:
            return
        try:
            with open(path, "rb") as f:
                f.seek(start)
                rem = length
                while rem > 0:
                    chunk = f.read(min(262144, rem))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    rem -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def read_json_body(self):
        n = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(n) if n > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_HEAD(self):
        self._handle_get(head_only=True)

    def do_GET(self):
        self._handle_get(head_only=False)

    def _handle_get(self, head_only=False):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/" and "token" in qs and hmac.compare_digest(qs["token"][0], SESSION_TOKEN):
            self.send_response(302)
            self.send_header("Set-Cookie", f"ls_sess={SESSION_TOKEN}; Path=/; Max-Age=2592000; HttpOnly; SameSite=Lax")
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path == "/" or path == "/index.html":
            self.send_file_stream(os.path.join(APP_DIR, "index.html"), "text/html; charset=utf-8", head_only=head_only)
            return

        if path == "/api/health":
            self.send_json({"ok": True})
            return

        if path in ("/static/pdf.min.js", "/static/pdf.worker.min.js", "/static/icon.svg", "/static/icon-180.png"):
            fn = os.path.basename(path)
            ctype = "application/javascript; charset=utf-8" if fn.endswith(".js") else ("image/svg+xml" if fn.endswith(".svg") else "image/png")
            self.send_file_stream(os.path.join(STATIC_DIR, fn), ctype, cache_sec=604800, head_only=head_only)
            return

        if path == "/manifest.json":
            self.send_json({
                "name": APP_TITLE,
                "short_name": APP_TITLE,
                "start_url": "/",
                "display": "standalone",
                "background_color": "#0c0c0d",
                "theme_color": "#0c0c0d",
                "icons": [
                    {"src": "/static/icon.svg", "sizes": "any", "type": "image/svg+xml"},
                    {"src": "/static/icon-180.png", "sizes": "180x180", "type": "image/png"},
                ],
            })
            return

        if path == "/api/me":
            authed = self.is_authed()
            if not authed:
                self.send_json({"authed": False, "title": APP_TITLE})
                return
            with DB_LOCK:
                con = get_db()
                counts = {}
                for row in con.execute("SELECT status, COUNT(*) as c, COALESCE(SUM(size),0) as b FROM decisions GROUP BY status"):
                    counts[row["status"]] = {"count": row["c"], "bytes": row["b"]}
                hist_cnt = con.execute("SELECT COUNT(DISTINCT batch_id) FROM history").fetchone()[0]
                freed_row = con.execute("SELECT val FROM stats_meta WHERE key='freed_bytes'").fetchone()
                freed_bytes = freed_row["val"] if freed_row else 0
                con.close()
            scopes = get_active_scopes()
            self.send_json({
                "authed": True,
                "title": APP_TITLE,
                "default_scope": DEFAULT_SCOPE,
                "counts": counts,
                "freed_bytes": freed_bytes,
                "can_undo": hist_cnt > 0,
                "scopes": scopes,
                "dests": [{"key": k, "label": v["label"], "path": v["path"]} for k, v in ARCHIVE_DESTS.items()],
            })
            return

        if not self.is_authed():
            self.send_json({"error": "Unauthorized"}, status=401)
            return

        if path == "/api/progress":
            with DB_LOCK:
                con = get_db()
                decided = {r["rel_path"] for r in con.execute("SELECT rel_path FROM decisions")}
                freed_row = con.execute("SELECT val FROM stats_meta WHERE key='freed_bytes'").fetchone()
                freed_bytes = freed_row["val"] if freed_row else 0
                trash_row = con.execute("SELECT COUNT(*) as c, COALESCE(SUM(size),0) as b FROM decisions WHERE status='trash'").fetchone()
                con.close()

            all_root = _get_root_items()
            scopes = [s for s in get_active_scopes() if s.get("id")]
            buckets = []
            if scopes:
                stats = {s["id"]: [0, 0, 0] for s in scopes}  # [total, rem, rem_bytes]
                prefixes = [(s["id"], s["id"] + "/") for s in scopes]
                for it in all_root:
                    rp = it["rel_path"]
                    is_rem = rp not in decided
                    sz = it["size"]
                    for sid, pref in prefixes:
                        if rp.startswith(pref):
                            st = stats[sid]
                            st[0] += 1
                            if is_rem:
                                st[1] += 1
                                st[2] += sz
                for s in scopes:
                    tot_n, rem_n, rem_b = stats[s["id"]]
                    done_n = tot_n - rem_n
                    pct = round((done_n / tot_n) * 100, 1) if tot_n else 100.0
                    buckets.append({
                        "id": s["id"],
                        "label": s["label"],
                        "total_files": tot_n,
                        "done_files": done_n,
                        "remaining_files": rem_n,
                        "remaining_bytes": rem_b,
                        "pct": pct,
                    })
            else:
                tot_n = len(all_root)
                rem = [x for x in all_root if x["rel_path"] not in decided]
                rem_n = len(rem)
                done_n = tot_n - rem_n
                pct = round((done_n / tot_n) * 100, 1) if tot_n else 100.0
                buckets.append({
                    "id": "",
                    "label": "All Files",
                    "total_files": tot_n,
                    "done_files": done_n,
                    "remaining_files": rem_n,
                    "remaining_bytes": sum(x["size"] for x in rem),
                    "pct": pct,
                })
            self.send_json({
                "buckets": buckets,
                "freed_bytes": freed_bytes,
                "trash_bytes": trash_row["b"],
                "trash_count": trash_row["c"],
            })
            return

        if path == "/api/folders":
            scope = (qs.get("scope", [DEFAULT_SCOPE])[0]).strip("/")
            sort_by = qs.get("sort", ["largest"])[0]
            limit = min(int(qs.get("limit", ["35"])[0]), 100)

            all_items = scan_scope(scope)
            with DB_LOCK:
                con = get_db()
                decided = {r["rel_path"] for r in con.execute("SELECT rel_path FROM decisions")}
                con.close()

            remaining = [it for it in all_items if it["rel_path"] not in decided]
            # Group remaining files by immediate child directory under scope
            prefix = (scope + "/") if scope else ""
            groups = {}
            loose_files = []
            for it in remaining:
                rp = it["rel_path"]
                sub = rp[len(prefix):] if (prefix and rp.startswith(prefix)) else rp
                if "/" not in sub:
                    loose_files.append(it)
                    continue
                child_dir = sub.split("/", 1)[0]
                frel = f"{scope}/{child_dir}" if scope else child_dir
                g = groups.get(frel)
                if g is None:
                    g = {"folder_rel": frel, "name": child_dir, "files": [], "size": 0, "mtime": 0}
                    groups[frel] = g
                g["files"].append(it)
                g["size"] += it["size"]
                if it["mtime"] > g["mtime"]:
                    g["mtime"] = it["mtime"]

            cards = []
            for g in groups.values():
                files = g["files"]
                files_by_sz = sorted(files, key=lambda x: -x["size"])
                ext_counts = Counter((x["ext"].upper().lstrip(".") or "FILE") for x in files)
                top_exts = [f"{cnt} {ext}" for ext, cnt in ext_counts.most_common(4)]
                previews = [x["rel_path"] for x in files_by_sz if x["kind"] in ("image", "video", "epub", "model3d")][:4]
                top_files = [{"name": x["name"], "size": x["size"], "kind": x["kind"], "ext": x["ext"]} for x in files_by_sz[:7]]
                cards.append({
                    "is_folder": True,
                    "folder_rel": g["folder_rel"],
                    "name": g["name"],
                    "parent": scope,
                    "file_count": len(files),
                    "size": g["size"],
                    "mtime": g["mtime"],
                    "top_exts": top_exts,
                    "previews": previews,
                    "top_files": top_files,
                })

            if sort_by == "largest":
                cards.sort(key=lambda x: (-x["size"], x["name"]))
            elif sort_by == "newest":
                cards.sort(key=lambda x: (-x["mtime"], x["name"]))
            elif sort_by == "oldest":
                cards.sort(key=lambda x: (x["mtime"], x["name"]))
            elif sort_by == "shuffle":
                random.shuffle(cards)
            else:
                cards.sort(key=lambda x: x["name"].lower())

            self.send_json({
                "scope": scope,
                "folder_count": len(cards),
                "loose_file_count": len(loose_files),
                "total_remaining_bytes": sum(c["size"] for c in cards),
                "items": cards[:limit],
            })
            return

        if path == "/api/queue":
            scope = qs.get("scope", [DEFAULT_SCOPE])[0]
            flt = qs.get("filter", ["all"])[0]
            sort_by = qs.get("sort", ["largest"])[0]
            limit = min(int(qs.get("limit", ["30"])[0]), 100)

            all_items = scan_scope(scope)
            with DB_LOCK:
                con = get_db()
                decided = {r["rel_path"] for r in con.execute("SELECT rel_path FROM decisions")}
                con.close()

            remaining = [it for it in all_items if it["rel_path"] not in decided]
            folder_counts = {}
            for it in remaining:
                folder_counts[it["folder"]] = folder_counts.get(it["folder"], 0) + 1

            if flt == "image":
                filtered = [it for it in remaining if it["kind"] == "image"]
            elif flt == "doc":
                filtered = [it for it in remaining if it["kind"] in ("doc", "pdf", "epub")]
            elif flt == "media":
                filtered = [it for it in remaining if it["kind"] in ("video", "audio")]
            elif flt == "big":
                filtered = [it for it in remaining if it["size"] >= 10 * 1024 * 1024]
            else:
                filtered = remaining

            if sort_by == "largest":
                filtered.sort(key=lambda x: (-x["size"], x["rel_path"]))
            elif sort_by == "newest":
                filtered.sort(key=lambda x: (-x["mtime"], x["rel_path"]))
            elif sort_by == "oldest":
                filtered.sort(key=lambda x: (x["mtime"], x["rel_path"]))
            elif sort_by == "shuffle":
                filtered = list(filtered)
                random.shuffle(filtered)
            else:
                filtered.sort(key=lambda x: (x["folder"], x["name"]))

            out = []
            for it in filtered[:limit]:
                d = dict(it)
                d["folder_remaining"] = folder_counts.get(it["folder"], 1)
                out.append(d)

            self.send_json({
                "total_in_scope": len(all_items),
                "remaining_in_scope": len(remaining),
                "matching_filter": len(filtered),
                "total_remaining_bytes": sum(x["size"] for x in filtered),
                "items": out,
            })
            return

        if path == "/api/list":
            status = qs.get("status", ["star"])[0]
            limit = min(int(qs.get("limit", ["200"])[0]), 500)
            with DB_LOCK:
                con = get_db()
                rows = [
                    dict(r) for r in con.execute(
                        "SELECT rel_path, status, size, moved_to, updated_at FROM decisions WHERE status=? ORDER BY updated_at DESC LIMIT ?",
                        (status, limit),
                    )
                ]
                tot = con.execute("SELECT COUNT(*) as c, COALESCE(SUM(size),0) as b FROM decisions WHERE status=?", (status,)).fetchone()
                con.close()
            for r in rows:
                r["name"] = os.path.basename(r["rel_path"])
                r["folder"] = os.path.dirname(r["rel_path"])
                r["ext"] = os.path.splitext(r["name"])[1].lower()
                r["kind"] = classify_kind(r["ext"])
            self.send_json({"count": tot["c"], "bytes": tot["b"], "items": rows})
            return

        if path in ("/api/preview", "/api/raw", "/api/text", "/api/video-clip", "/api/video-info"):
            rel = qs.get("path", [""])[0]
            in_trash = qs.get("trash", ["0"])[0] == "1"
            try:
                abs_p = safe_trash_path(rel) if in_trash else safe_inbox_path(rel)
            except ValueError:
                self.send_error(403)
                return
            if not os.path.isfile(abs_p):
                self.send_error(404)
                return
            ext = os.path.splitext(abs_p)[1].lower()
            kind = classify_kind(ext)
            if path == "/api/raw":
                self.send_file_stream(abs_p, head_only=head_only, sandbox=True)
                return
            if path == "/api/text":
                self.send_json(extract_text_preview(abs_p, ext))
                return
            if path == "/api/video-info":
                self.send_json(probe_video(abs_p))
                return
            if path == "/api/video-clip":
                clip = get_or_make_video_clip(abs_p)
                if not clip:
                    self.send_error(500)
                    return
                self.send_file_stream(clip, "video/mp4", cache_sec=86400, head_only=head_only, sandbox=True)
                return
            thumb = get_or_make_thumbnail(abs_p, ext, kind)
            if not thumb:
                self.send_error(404)
                return
            self.send_file_stream(thumb, cache_sec=86400, head_only=head_only, sandbox=True)
            return

        self.send_error(404)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/login":
            ip = self.client_address[0]
            retry = check_login_rate_limit(ip)
            if retry > 0:
                self.send_json(
                    {"ok": False, "error": f"Too many attempts. Try again in {retry}s."},
                    status=429,
                    extra_headers={"Retry-After": str(retry)},
                )
                return
            body = self.read_json_body()
            pin = str(body.get("pin", "")).strip()
            if hmac.compare_digest(pin, str(CONFIG["pin"])):
                clear_login_fails(ip)
                self.send_json(
                    {"ok": True},
                    extra_headers={"Set-Cookie": f"ls_sess={SESSION_TOKEN}; Path=/; Max-Age=2592000; HttpOnly; SameSite=Lax"},
                )
            else:
                record_login_fail(ip)
                self.send_json({"ok": False, "error": "Wrong PIN"}, status=401)
            return

        if not self.is_authed():
            self.send_json({"error": "Unauthorized"}, status=401)
            return

        body = self.read_json_body()

        if path == "/api/decide":
            rel = (body.get("rel_path") or "").strip("/")
            action = body.get("action")
            if action not in ("keep", "star", "trash"):
                self.send_json({"error": "Invalid action"}, status=400)
                return
            try:
                src_abs = safe_inbox_path(rel)
            except ValueError as e:
                self.send_json({"error": str(e)}, status=403)
                return
            if not os.path.isfile(src_abs):
                self.send_json({"error": "File not found"}, status=404)
                return

            sz = os.path.getsize(src_abs)
            dst_abs = ""
            if action == "trash":
                dst_abs = unique_path(safe_trash_path(rel))
                os.makedirs(os.path.dirname(dst_abs), exist_ok=True)
                shutil.move(src_abs, dst_abs)
                cleanup_empty_parents(src_abs, INBOX_REAL)
                cache_remove_paths([rel])

            batch_id = secrets.token_hex(8)
            now = time.time()
            with DB_LOCK:
                con = get_db()
                prev = con.execute("SELECT status FROM decisions WHERE rel_path=?", (rel,)).fetchone()
                prev_status = prev["status"] if prev else None
                con.execute(
                    "INSERT OR REPLACE INTO decisions(rel_path, status, size, moved_to, updated_at) VALUES (?,?,?,?,?)",
                    (rel, action, sz, dst_abs, now),
                )
                con.execute(
                    "INSERT INTO history(batch_id, action, rel_path, prev_status, src_abs, dst_abs, size, created_at) VALUES (?,?,?,?,?,?,?,?)",
                    (batch_id, action, rel, prev_status, src_abs, dst_abs, sz, now),
                )
                con.commit()
                con.close()
            self.send_json({"ok": True, "action": action, "rel_path": rel})
            return

        if path in ("/api/decide-folder", "/api/decide-subtree"):
            folder_rel = (body.get("folder_rel") or "").strip("/")
            action = body.get("action")
            recursive = (path == "/api/decide-subtree") or bool(body.get("recursive"))
            if action not in ("keep", "star", "trash") or not folder_rel:
                self.send_json({"error": "Invalid folder action"}, status=400)
                return
            try:
                folder_abs = safe_inbox_path(folder_rel)
            except ValueError as e:
                self.send_json({"error": str(e)}, status=403)
                return
            if not os.path.isdir(folder_abs):
                self.send_json({"error": "Folder not found"}, status=404)
                return

            with DB_LOCK:
                con = get_db()
                decided = {r["rel_path"] for r in con.execute("SELECT rel_path FROM decisions")}
                con.close()

            target_files = []
            if recursive:
                for it in scan_scope(folder_rel):
                    if it["rel_path"] not in decided:
                        target_files.append((it["rel_path"], safe_inbox_path(it["rel_path"]), it["size"]))
            else:
                for f in sorted(os.listdir(folder_abs)):
                    if f in SKIP_FILES or f.startswith("._") or f.startswith("@"):
                        continue
                    src_abs = os.path.join(folder_abs, f)
                    if not os.path.isfile(src_abs) or os.path.islink(src_abs):
                        continue
                    rel = f"{folder_rel}/{f}"
                    if rel not in decided:
                        target_files.append((rel, src_abs, os.path.getsize(src_abs)))

            batch_id = secrets.token_hex(8)
            now = time.time()
            affected = 0
            total_sz = 0
            with DB_LOCK:
                con = get_db()
                for rel, src_abs, sz in target_files:
                    if not os.path.isfile(src_abs):
                        continue
                    dst_abs = ""
                    if action == "trash":
                        dst_abs = unique_path(safe_trash_path(rel))
                        os.makedirs(os.path.dirname(dst_abs), exist_ok=True)
                        shutil.move(src_abs, dst_abs)
                    con.execute(
                        "INSERT OR REPLACE INTO decisions(rel_path, status, size, moved_to, updated_at) VALUES (?,?,?,?,?)",
                        (rel, action, sz, dst_abs, now),
                    )
                    con.execute(
                        "INSERT INTO history(batch_id, action, rel_path, prev_status, src_abs, dst_abs, size, created_at) VALUES (?,?,?,?,?,?,?,?)",
                        (batch_id, action, rel, None, src_abs, dst_abs, sz, now),
                    )
                    affected += 1
                    total_sz += sz
                con.commit()
                con.close()
            if action == "trash":
                # Clean up any empty dirs left inside folder_abs
                for r, ds, fs in os.walk(folder_abs, topdown=False):
                    try:
                        if not os.listdir(r):
                            os.rmdir(r)
                    except OSError:
                        pass
                cleanup_empty_parents(os.path.join(folder_abs, "_"), INBOX_REAL)
                cache_remove_paths([rel for rel, _, _ in target_files])
            self.send_json({"ok": True, "affected": affected, "bytes": total_sz})
            return

        if path == "/api/move-folder":
            folder_rel = (body.get("folder_rel") or "").strip("/")
            dest_key = body.get("dest_key", "")
            if dest_key not in ARCHIVE_DESTS or not folder_rel:
                self.send_json({"error": "Invalid move-folder request"}, status=400)
                return
            try:
                folder_abs = safe_inbox_path(folder_rel)
            except ValueError as e:
                self.send_json({"error": str(e)}, status=403)
                return
            if not os.path.isdir(folder_abs):
                self.send_json({"error": "Folder not found"}, status=404)
                return

            dest_root = ARCHIVE_DESTS[dest_key]["path"]
            try:
                parent_dest = safe_dest_dir(dest_root, body.get("subfolder", ""))
            except ValueError as e:
                self.send_json({"error": str(e)}, status=403)
                return
            os.makedirs(parent_dest, exist_ok=True)
            dst_folder = unique_path(os.path.join(parent_dest, os.path.basename(folder_abs)))

            items = scan_scope(folder_rel)
            shutil.move(folder_abs, dst_folder)
            cleanup_empty_parents(os.path.join(folder_abs, "_"), INBOX_REAL)
            cache_remove_paths([it["rel_path"] for it in items])

            batch_id = secrets.token_hex(8)
            now = time.time()
            total_sz = 0
            with DB_LOCK:
                con = get_db()
                for it in items:
                    rel = it["rel_path"]
                    sub_rel = rel[len(folder_rel)+1:] if rel.startswith(folder_rel + "/") else os.path.basename(rel)
                    src_a = os.path.join(folder_abs, sub_rel)
                    dst_a = os.path.join(dst_folder, sub_rel)
                    con.execute(
                        "INSERT OR REPLACE INTO decisions(rel_path, status, size, moved_to, updated_at) VALUES (?,?,?,?,?)",
                        (rel, "moved", it["size"], dst_a, now),
                    )
                    con.execute(
                        "INSERT INTO history(batch_id, action, rel_path, prev_status, src_abs, dst_abs, size, created_at) VALUES (?,?,?,?,?,?,?,?)",
                        (batch_id, "moved", rel, None, src_a, dst_a, it["size"], now),
                    )
                    total_sz += it["size"]
                con.commit()
                con.close()
            self.send_json({"ok": True, "moved_to": dst_folder, "affected": len(items), "bytes": total_sz})
            return

        if path == "/api/move":
            rel = (body.get("rel_path") or "").strip("/")
            dest_key = body.get("dest_key", "")
            if dest_key not in ARCHIVE_DESTS:
                self.send_json({"error": "Invalid destination"}, status=400)
                return
            try:
                src_abs = safe_inbox_path(rel)
            except ValueError as e:
                self.send_json({"error": str(e)}, status=403)
                return
            if not os.path.isfile(src_abs):
                self.send_json({"error": "File not found in inbox"}, status=404)
                return

            dest_root = ARCHIVE_DESTS[dest_key]["path"]
            try:
                target_dir = safe_dest_dir(dest_root, body.get("subfolder", ""))
            except ValueError as e:
                self.send_json({"error": str(e)}, status=403)
                return
            os.makedirs(target_dir, exist_ok=True)
            dst_abs = unique_path(os.path.join(target_dir, os.path.basename(src_abs)))
            sz = os.path.getsize(src_abs)
            shutil.move(src_abs, dst_abs)
            cleanup_empty_parents(src_abs, INBOX_REAL)
            cache_remove_paths([rel])

            batch_id = secrets.token_hex(8)
            now = time.time()
            with DB_LOCK:
                con = get_db()
                prev = con.execute("SELECT status FROM decisions WHERE rel_path=?", (rel,)).fetchone()
                prev_status = prev["status"] if prev else None
                con.execute(
                    "INSERT OR REPLACE INTO decisions(rel_path, status, size, moved_to, updated_at) VALUES (?,?,?,?,?)",
                    (rel, "moved", sz, dst_abs, now),
                )
                con.execute(
                    "INSERT INTO history(batch_id, action, rel_path, prev_status, src_abs, dst_abs, size, created_at) VALUES (?,?,?,?,?,?,?,?)",
                    (batch_id, "moved", rel, prev_status, src_abs, dst_abs, sz, now),
                )
                con.commit()
                con.close()
            self.send_json({"ok": True, "moved_to": dst_abs})
            return

        if path == "/api/undo":
            with DB_LOCK:
                con = get_db()
                last = con.execute("SELECT batch_id FROM history ORDER BY id DESC LIMIT 1").fetchone()
                if not last:
                    con.close()
                    self.send_json({"ok": False, "error": "Nothing to undo"})
                    return
                bid = last["batch_id"]
                rows = con.execute("SELECT * FROM history WHERE batch_id=? ORDER BY id DESC", (bid,)).fetchall()
                restored = 0
                for r in rows:
                    if r["action"] in ("trash", "moved") and r["dst_abs"] and os.path.isfile(r["dst_abs"]):
                        os.makedirs(os.path.dirname(r["src_abs"]), exist_ok=True)
                        shutil.move(r["dst_abs"], r["src_abs"])
                        cleanup_empty_parents(r["dst_abs"], TRASH_REAL)
                    if r["prev_status"]:
                        con.execute("UPDATE decisions SET status=?, moved_to='' WHERE rel_path=?", (r["prev_status"], r["rel_path"]))
                    else:
                        con.execute("DELETE FROM decisions WHERE rel_path=?", (r["rel_path"],))
                    restored += 1
                restored_paths = [r["rel_path"] for r in rows if r["action"] in ("trash", "moved")]
                con.execute("DELETE FROM history WHERE batch_id=?", (bid,))
                con.commit()
                con.close()
            cache_add_paths(restored_paths)
            self.send_json({"ok": True, "restored": restored})
            return

        if path == "/api/restore":
            rel = (body.get("rel_path") or "").strip("/")
            with DB_LOCK:
                con = get_db()
                row = con.execute("SELECT * FROM decisions WHERE rel_path=? AND status='trash'", (rel,)).fetchone()
                if not row:
                    con.close()
                    self.send_json({"error": "Not in trash"}, status=404)
                    return
                src_trash = row["moved_to"] or safe_trash_path(rel)
                dst_orig = safe_inbox_path(rel)
                if os.path.isfile(src_trash):
                    os.makedirs(os.path.dirname(dst_orig), exist_ok=True)
                    shutil.move(src_trash, dst_orig)
                    cleanup_empty_parents(src_trash, TRASH_REAL)
                con.execute("DELETE FROM decisions WHERE rel_path=?", (rel,))
                con.commit()
                con.close()
            cache_add_paths([rel])
            self.send_json({"ok": True})
            return

        if path == "/api/empty-trash":
            freed = 0
            count = 0
            if os.path.isdir(TRASH_REAL):
                for r, ds, fs in os.walk(TRASH_REAL, topdown=False):
                    for f in fs:
                        fp = os.path.join(r, f)
                        try:
                            freed += os.path.getsize(fp)
                            os.remove(fp)
                            count += 1
                        except OSError:
                            pass
                    for d in ds:
                        try: os.rmdir(os.path.join(r, d))
                        except OSError: pass
            with DB_LOCK:
                con = get_db()
                con.execute("DELETE FROM decisions WHERE status='trash'")
                con.execute("DELETE FROM history WHERE action='trash'")
                con.execute("INSERT INTO stats_meta(key, val) VALUES ('freed_bytes', ?) ON CONFLICT(key) DO UPDATE SET val = val + excluded.val", (freed,))
                con.commit()
                con.close()
            self.send_json({"ok": True, "deleted_files": count, "freed_bytes": freed})
            return

        self.send_error(404)

def main():
    host = CONFIG.get("host", "127.0.0.1")
    port = int(CONFIG.get("port", 8787))
    server = ThreadingHTTPServer((host, port), SwiperHandler)
    tools = " ".join(f"{k}={'ok' if v else 'missing'}" for k, v in [
        ("ffmpeg", FFMPEG), ("magick", IMAGEMAGICK), ("7z", SEVENZ), ("unrar", UNRAR)
    ])
    print(f"{APP_TITLE} listening on http://{host}:{port}", flush=True)
    print(f"Root:   {INBOX_REAL}", flush=True)
    print(f"Trash:  {TRASH_REAL}", flush=True)
    print(f"PIN:    {CONFIG['pin']}", flush=True)
    print(f"Login:  http://{host}:{port}/?token={SESSION_TOKEN}", flush=True)
    print(f"Tools:  {tools}", flush=True)
    threading.Thread(target=prune_cache_dirs, args=(MAX_CACHE_BYTES,), daemon=True).start()
    threading.Thread(target=_get_root_items, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass

if __name__ == "__main__":
    main()
