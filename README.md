# FileDeck

A lightweight, self-hosted, mobile-first swipe tool for triaging messy folders on a NAS, external drive dump, or local machine.

Built with **Python's standard library + SQLite** (zero pip packages, zero Node build step) so it runs straight on a Synology NAS, Raspberry Pi, laptop, or tiny Docker container.

## Why FileDeck?

Most "Tinder for files" tools only handle photos on your phone or require a full Immich/Nextcloud stack. FileDeck is built for clearing out the 50,000-file graveyard folders from old laptops and hard drives:

- **All-file previews on mobile:**
  - **Images & RAWs:** JPG, PNG, WebP, GIF, HEIC, TIFF, PSD, DNG, ARW, CR2, CR3, NEF, RAF (tap for fullscreen zoomable lightbox)
  - **Videos:** 2x2 storyboard preview generated via `ffmpeg` + on-demand 20-second H.264/AAC playable clip (handles legacy `.avi`, `.mkv`, `.wmv`, `.mov`)
  - **PDFs:** Multi-page in-card viewer powered by bundled PDF.js over HTTP Range requests (`206 Partial Content`), so even 1 GB PDFs open smoothly on a phone without downloading the whole file
  - **Documents & Books:** `.docx`, `.xlsx`, `.rtf`, `.md`, `.txt`, code files, and `.epub` cover + metadata extraction
  - **Archives & 3D:** `.zip`, `.rar`, `.7z`, `.apkg` entry listings, plus embedded preview thumbnails for Rhino `.3dm` models
- **Folder-as-a-Card mode:** Toggle between `Files` and `Folders` to triage entire subfolders at once with a 2x2 media collage (or top-files manifest), drill into any folder, or move/trash the whole folder in one swipe.
- **Safe by default:** Swiping left never permanently deletes anything—it moves files into `_FILEDECK_TRASH` inside your root folder, with multi-step batch Undo (even for whole folders) and a manual **Empty Trash** confirmation.
- **Progress tracking:** Live per-folder completion bars plus total space freed and queued in trash.

## Quick Start

### Bare Metal (Python 3.8+, no dependencies)

```bash
git clone https://github.com/YOUR_USERNAME/filedeck.git
cd filedeck
python3 server.py --root /path/to/unsorted-folder
```

On first launch, FileDeck creates `data/config.json` with a random 6-digit PIN and prints a direct bookmark login URL:

```text
FileDeck listening on http://127.0.0.1:8787
Root:   /path/to/unsorted-folder
Trash:  /path/to/unsorted-folder/_FILEDECK_TRASH
PIN:    482913
Login:  http://127.0.0.1:8787/?token=...
Tools:  ffmpeg=ok magick=ok 7z=ok unrar=missing
```

To expose on your local network (or over Tailscale):

```bash
# Recommended with Tailscale userspace/serve, or bind to your Tailscale IP:
python3 server.py --root /path/to/unsorted-folder --host 100.x.y.z --port 8787
```

### Docker Compose

Edit the volume path in `docker-compose.yml`, then run:

```bash
docker compose up -d
docker compose logs -f filedeck   # view auto-generated PIN & login URL
```

## Controls

| Action | Touch / Mouse | Keyboard |
| :--- | :--- | :--- |
| **Trash** (move to `_FILEDECK_TRASH`) | Swipe left | `←` |
| **Keep** (mark reviewed, leave in place) | Swipe right | `→` |
| **Star** (bookmark for later) | Swipe up | `↑` |
| **Skip** (defer to back of session) | Swipe down | `↓` |
| **Undo** last file or folder batch | Tap Undo | `Z` |
| **Fullscreen lightbox** | Tap image | `Esc` to close |

## Configuration

FileDeck reads `<data-dir>/config.json` (auto-created on first run). Copy [`config.example.json`](config.example.json) to `data/config.json` to customize:

- **`root`**: Directory to triage (`--root` / `FILEDECK_ROOT`).
- **`trash_dir`**: Relative folder inside `root` (default `_FILEDECK_TRASH`) or an absolute path.
- **`exclude`**: Top-level filenames or directories inside `root` that FileDeck will completely ignore and refuse to touch (useful for disk images or active backups).
- **`scopes`**: Optional list of `{"id": "relative/path", "label": "Display Name"}`. When empty, FileDeck automatically discovers every top-level subfolder in `root`.
- **`destinations`**: Optional map of archive targets for the **Move** sheet (e.g., `photos`, `documents`, `archive`).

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

## Optional Preview Tools

FileDeck runs without external tools (native images, PDFs, Office docs, text, audio, and `.zip` archives work out of the box). Installing any of the following enables richer previews automatically (or drop static binaries into `./bin/`):

- **`ffmpeg` + `ffprobe`**: Video 2x2 storyboards and playable H.264 preview clips for `.avi`/`.mkv`/`.mov`
- **ImageMagick (`magick` or `convert`)**: HEIC, PSD, TIFF, RAW thumbnails, 2x2 storyboard stitching, EPUB covers, and `.3dm` previews
- **`7z` (`p7zip`) / `unrar`**: Contents listing for `.7z` and `.rar` archives

## Security Note

FileDeck is designed for **private networks**—localhost, Tailscale, WireGuard, or a trusted LAN behind an HTTPS reverse proxy. It binds to `127.0.0.1` by default and uses a 6-digit PIN with an `HttpOnly` HMAC session cookie. Do not expose it directly to the public internet without TLS and your own authentication layer.

## License

MIT — see [`LICENSE`](LICENSE). Third-party [`static/pdf.min.js`](static/pdf.min.js) and [`static/pdf.worker.min.js`](static/pdf.worker.min.js) are Apache-2.0 (Mozilla PDF.js v3.11.174).
