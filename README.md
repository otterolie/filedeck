# FileDeck

**Tinder-style file and folder triage for messy NAS drives, old laptop backups, and unsorted archives.**

A single-file, zero-dependency **Python 3 + SQLite** web app built to run on a Synology NAS, Raspberry Pi, home server, or laptop—and used comfortably from your phone over Tailscale or LAN.

![FileDeck mobile screenshots showing Files view, Folders 2x2 collage mode, and Progress dashboard](docs/preview.png)

---

## Why FileDeck?

Most open-source swipe organizers are photos-only, phone-local, or tied to a heavy Immich/Nextcloud stack. FileDeck is built for clearing out the 50,000-file graveyard folders from old hard drives and Time Machine exports:

- **Triage whole folders or single files:** Toggle `Files | Folders` in the top bar. Folders mode groups subdirectories into cards with a **2×2 media collage** (or top-files manifest), letting you trash, keep, move, or drill into an entire subfolder in one swipe.
- **Real previews for almost every file type:** Photos, RAWs, PSD/HEIC, videos (2×2 storyboard + playable 20s H.264 clip for legacy `.avi`/`.mkv`), huge PDFs streamed page-by-page over HTTP Range requests (`206 Partial Content`), `.docx`/`.xlsx`/`.rtf`/`.md`/code, `.epub` covers, `.zip`/`.rar`/`.7z` listings, and Rhino `.3dm` thumbnails.
- **Non-destructive by default:** Swiping left never deletes immediately—it moves items into `_FILEDECK_TRASH` inside your root folder, with multi-step batch Undo (even for whole folders) and a manual **Empty Trash** confirmation.
- **Zero pip packages, zero Node build step:** Pure Python standard library (`http.server` + `sqlite3`), pre-warmed `os.scandir` index with incremental swipe updates, and bundled PDF.js.
- **Installable PWA:** Add to Home Screen on iOS/Android for a full-screen, gesture-native dark interface.

---

## Quick Start

### Option 1: Bare Metal (Python 3.8+, no dependencies)

```bash
git clone https://github.com/YOUR_USERNAME/filedeck.git
cd filedeck
python3 server.py --root /path/to/unsorted-folder
```

On first launch, FileDeck generates `data/config.json` with a random 6-digit PIN and prints a one-tap bookmark URL:

```text
FileDeck listening on http://127.0.0.1:8787
Root:   /path/to/unsorted-folder
Trash:  /path/to/unsorted-folder/_FILEDECK_TRASH
PIN:    482913
Login:  http://127.0.0.1:8787/?token=...
Tools:  ffmpeg=ok magick=ok 7z=ok unrar=missing
```

To reach it from your phone over **Tailscale** or your **LAN**:

```bash
# Tailscale (bind to your Tailscale IP, or keep 127.0.0.1 with Tailscale userspace/serve)
python3 server.py --root /path/to/unsorted-folder --host 100.x.y.z --port 8787
```

### Option 2: Docker Compose

Edit the `/inbox` volume path in [`docker-compose.yml`](docker-compose.yml), then start it:

```bash
docker compose up -d
docker compose logs -f filedeck   # displays auto-generated PIN & login URL
```

The container bundles `ffmpeg`, `imagemagick`, and `p7zip-full`, plus a built-in `/api/health` healthcheck.

### Option 3: Linux `systemd` / Synology NAS

<details>
<summary>Sample <code>systemd</code> unit &amp; Synology NAS notes</summary>

Create `/etc/systemd/system/filedeck.service`:

```ini
[Unit]
Description=FileDeck swipe file triage
After=network-online.target

[Service]
Type=simple
User=YOUR_USER
WorkingDirectory=/opt/filedeck
ExecStart=/usr/bin/python3 /opt/filedeck/server.py --config /opt/filedeck/data/config.json
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Then enable it:
```bash
sudo systemctl daemon-reload && sudo systemctl enable --now filedeck
```

**Synology NAS tip:** Synology's Tailscale package runs in userspace networking mode and forwards Tailscale requests directly to `127.0.0.1:<port>`. Keeping `"host": "127.0.0.1"` makes FileDeck reachable from your phone over Tailscale with zero LAN exposure. If Synology's built-in `/usr/bin/ffmpeg` lacks H.264/Xvid codecs, drop static `ffmpeg` and `ffprobe` binaries into `./bin/`—FileDeck checks `./bin/` before `PATH`.

</details>

---

## Controls

| Action | Touch / Drag | Keyboard |
| :--- | :--- | :--- |
| **Trash** (move to `_FILEDECK_TRASH`) | Swipe left | `←` |
| **Keep** (mark reviewed, leave in place) | Swipe right | `→` |
| **Star** (bookmark for later review) | Swipe up | `↑` |
| **Skip** (defer to back of session) | Swipe down | `↓` |
| **Undo** last file or folder batch | Tap Undo | `Z` |
| **Fullscreen lightbox** | Tap image / expand icon | `Esc` to close |

---

## Preview Support

FileDeck works out of the box with zero external tools. Installing optional CLI tools (or placing static binaries in `./bin/`) unlocks richer previews automatically:

| File Types | Preview Experience | Dependency |
| :--- | :--- | :--- |
| `.jpg`, `.png`, `.webp`, `.gif`, `.svg` | Direct image + tap-to-zoom lightbox | Built-in |
| `.heic`, `.psd`, `.tif`, `.dng`, `.arw`, `.cr2`, `.cr3`, `.nef`, `.raf` | Auto-oriented JPEG thumbnail | `magick` or `convert` (ImageMagick) |
| `.mp4`, `.mov`, `.mkv`, `.avi`, `.wmv`, `.webm`, `.flv` | 2×2 storyboard + on-demand 20s H.264/AAC clip | `ffmpeg` + `ffprobe` (+ ImageMagick for 2×2 stitch) |
| `.pdf` | Page-by-page canvas viewer over HTTP `Range` (`206`) | Built-in (bundled PDF.js) |
| `.docx`, `.xlsx`, `.rtf`, `.md`, `.txt`, code files | Formatted text / sheet table preview | Built-in |
| `.epub` | Book cover image + OPF metadata | Built-in (+ ImageMagick for resizing) |
| `.zip`, `.apkg`, `.mzp` | Entry listing with file sizes | Built-in |
| `.7z`, `.tar`, `.gz` / `.rar` | Archive entry listing | `7z` (`p7zip`) / `unrar` |
| `.mp3`, `.m4a`, `.wav`, `.flac`, `.ogg` | Native HTML5 audio player | Built-in |
| `.3dm` (Rhino 3D) | Embedded PNG viewport thumbnail | ImageMagick |

---

## Configuration

Copy [`config.example.json`](config.example.json) to `data/config.json` to customize:

```json
{
  "title": "FileDeck",
  "root": "/path/to/unsorted-folder",
  "trash_dir": "_FILEDECK_TRASH",
  "host": "127.0.0.1",
  "port": 8787,
  "default_scope": "",
  "exclude": ["important-backup.img.gz"],
  "max_cache_mb": 500,
  "scopes": [],
  "destinations": {
    "photos": { "label": "Photos", "path": "/path/to/photos" },
    "archive": { "label": "Archive", "path": "/path/to/archive" }
  }
}
```

- **`scopes`**: Leave empty (`[]`) to automatically list every top-level subfolder inside `root` in both the scope picker and the **Progress** tab, or define custom `{"id": "relative/path", "label": "Name"}` shortcuts.
- **`destinations`**: Optional targets for the **Move** sheet (supports both single files and whole folders, plus optional subfolder entry).
- **`exclude`**: Top-level files or directories FileDeck will never index, preview, move, or delete (`403 Forbidden`).
- **`max_cache_mb`**: Soft cap for `data/thumb_cache` and `data/clip_cache` (oldest files are pruned on startup; pass `--clear-cache` to wipe caches immediately).

### CLI Flags & Environment Variables

| Flag | Environment Variable | Default |
| :--- | :--- | :--- |
| `--root` | `FILEDECK_ROOT` | `config.json["root"]` |
| `--host` | `FILEDECK_HOST` | `127.0.0.1` |
| `--port` | `FILEDECK_PORT` | `8787` |
| `--data-dir` | `FILEDECK_DATA_DIR` | `./data` |
| `--config` | `FILEDECK_CONFIG` | `<data-dir>/config.json` |
| `--pin` | `FILEDECK_PIN` | Auto-generated 6 digits |
| `--title` | `FILEDECK_TITLE` | `FileDeck` |
| `--clear-cache` | — | `false` |

---

## Security Model

FileDeck is designed for **private networks** (localhost, Tailscale, WireGuard, or a trusted LAN behind an HTTPS reverse proxy):

- Binds to `127.0.0.1` by default.
- Constant-time 6-digit PIN authentication with per-IP brute-force rate limiting (5 failures → 60s lockout, HTTP `429`) and `HttpOnly; SameSite=Lax` HMAC session cookies.
- Strict `realpath` containment checks on root, trash, and move destination paths to prevent directory traversal.
- User-supplied files streamed via `/api/raw`, `/api/preview`, and `/api/video-clip` include `Content-Security-Policy: sandbox` and `X-Content-Type-Options: nosniff` so untrusted `.svg`/`.html` files cannot execute scripts in the app origin.
- Never permanently deletes files on swipe; deletion only happens when you explicitly confirm **Empty Trash**.

Do not expose FileDeck directly to the public internet without TLS and an external auth layer.

---

## License

MIT — see [`LICENSE`](LICENSE). Bundled [`static/pdf.min.js`](static/pdf.min.js) and [`static/pdf.worker.min.js`](static/pdf.worker.min.js) are Apache-2.0 (Mozilla PDF.js v3.11.174).
