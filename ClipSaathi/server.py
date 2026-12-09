"""
ClipSaathi web app — a simple website on your own computer for clipper.py.

  python server.py          then open http://localhost:8000

Uses only Python's built-in modules (no extra installs).
Videos and clips stay on your computer in the "jobs" folder.
"""

import json
import mimetypes
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

HERE = Path(__file__).resolve().parent
WEB = HERE / "web"
JOBS = HERE / "jobs"
ENV_FILE = HERE / ".env"
PORT = int(os.environ.get("CLIPSAATHI_PORT", "8000"))
HOST = "127.0.0.1"  # only this computer can open the app

JOBS.mkdir(exist_ok=True)
mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("text/javascript", ".js")

OPTION_RULES = {
    "clips": (int, 1, 20, 10),
    "min": (int, 5, 120, 20),
    "max": (int, 10, 180, 60),
}
CHOICES = {
    "lang": ["auto", "hi", "en"],
    "layout": ["blur", "crop"],
    "style": ["yellow", "green", "box", "white"],
}

lock = threading.Lock()
work_queue = queue.Queue()


# --------------------------------------------------------------------------- jobs on disk

def job_dir(job_id):
    if not re.fullmatch(r"[a-f0-9]{12}", job_id or ""):
        return None
    d = JOBS / job_id
    return d if d.exists() else None


def read_job(job_id):
    d = job_dir(job_id)
    if not d:
        return None
    try:
        return json.loads((d / "job.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_job(job):
    with lock:
        path = JOBS / job["id"] / "job.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)


def update_job(job_id, **changes):
    job = read_job(job_id)
    if job:
        job.update(changes)
        write_job(job)
    return job


def job_view(job):
    """Job + its clips (from clips.json once rendering is done)."""
    out = dict(job)
    clips_file = JOBS / job["id"] / "out" / "clips.json"
    clips = []
    if clips_file.exists():
        try:
            clips = json.loads(clips_file.read_text(encoding="utf-8"))
        except ValueError:
            clips = []
    out["clips"] = [
        {**c, "url": f"/files/{job['id']}/{c['file']}", "length": round(c["end"] - c["start"], 1)}
        for c in clips
        if c.get("file") and (JOBS / job["id"] / "out" / c["file"]).exists()
    ]
    transcript = JOBS / job["id"] / "out" / "transcript.txt"
    out["has_transcript"] = transcript.exists()
    return out


def clean_options(raw):
    opts = {}
    for key, (cast, lo, hi, default) in OPTION_RULES.items():
        try:
            value = cast(raw.get(key, default))
        except (TypeError, ValueError):
            value = default
        opts[key] = max(lo, min(hi, value))
    if opts["min"] >= opts["max"]:
        opts["min"] = max(5, opts["max"] - 10)
    for key, allowed in CHOICES.items():
        value = raw.get(key)
        opts[key] = value if value in allowed else allowed[0]
    opts["captions"] = str(raw.get("captions", "true")).lower() != "false"
    return opts


# --------------------------------------------------------------------------- worker

STEP_PATTERNS = [
    (re.compile(r"^1-2/5"), 35, "Using saved transcript"),
    (re.compile(r"^1/5"), 5, "Extracting audio"),
    (re.compile(r"^2/5"), 12, "Transcribing speech"),
    (re.compile(r"^3/5"), 40, "Finding the best moments"),
    (re.compile(r"^4/5"), 50, "Rendering clips"),
    (re.compile(r"^5/5"), 97, "Finishing up"),
]
RENDER_LINE = re.compile(r"^\s*\[(\d+)/(\d+)\]")


def run_job(job_id):
    job = read_job(job_id)
    if not job:
        return
    d = JOBS / job_id
    opts = job["options"]
    downloaded_now = False
    if not job.get("video") and job.get("source_url"):
        update_job(job_id, status="running", step="Downloading from YouTube", progress=1, started_at=time.time(), error=None)
        try:
            video_name, title = download_video(job_id, job["source_url"], d)
        except Exception as e:  # noqa: BLE001
            update_job(job_id, status="failed", step="Failed", error=friendly_ytdlp_error(e), finished_at=time.time())
            return
        job = update_job(job_id, video=video_name, name=title or job["name"], progress=25)
        downloaded_now = True
    scale = (lambda p: 25 + int(p * 0.75)) if downloaded_now else (lambda p: p)
    cmd = [sys.executable, str(HERE / "clipper.py"), str(d / job["video"]),
           "--out", str(d / "out"),
           "--clips", str(opts["clips"]), "--lang", opts["lang"],
           "--min", str(opts["min"]), "--max", str(opts["max"]),
           "--layout", opts["layout"], "--style", opts["style"]]
    if not opts.get("captions", True):
        cmd.append("--no-captions")
    if job.get("reuse_clips"):
        cmd.append("--reuse-clips")
    if job.get("rerender"):
        # remove old clip videos, keep the transcript so only rendering runs again
        for old in (d / "out").glob("*.mp4"):
            old.unlink()

    update_job(job_id, status="running", step="Starting", progress=scale(2), error=None,
               **({} if downloaded_now else {"started_at": time.time()}))
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    log_lines = []
    try:
        proc = subprocess.Popen(cmd, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", env=env,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for line in proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            log_lines.append(line)
            changes = {"log": log_lines[-40:]}
            for pattern, pct, label in STEP_PATTERNS:
                if pattern.search(line.strip()):
                    changes.update(progress=scale(pct), step=label)
            m = RENDER_LINE.search(line)
            if m:
                done, total = int(m.group(1)), int(m.group(2))
                changes.update(progress=scale(50 + int(45 * done / total)), step=f"Rendering clip {done} of {total}")
            update_job(job_id, **changes)
        code = proc.wait()
    except Exception as e:  # noqa: BLE001 - show any failure to the user
        code = -1
        log_lines.append(str(e))

    if code == 0:
        update_job(job_id, status="done", step="Done", progress=100, finished_at=time.time(), log=log_lines[-40:], rerender=False, reuse_clips=False)
    else:
        error = next((l.replace("Error:", "").strip() for l in reversed(log_lines) if l.strip()), "Something went wrong")
        update_job(job_id, status="failed", step="Failed", error=error, finished_at=time.time(), log=log_lines[-40:], rerender=False, reuse_clips=False)


def worker():
    while True:
        job_id = work_queue.get()
        try:
            run_job(job_id)
        finally:
            work_queue.task_done()


def resume_unfinished():
    """Jobs that were queued or running when the app closed are started again."""
    for d in sorted(JOBS.iterdir(), key=lambda p: p.stat().st_mtime):
        job = read_job(d.name)
        if job and job.get("status") in ("queued", "running"):
            update_job(job["id"], status="queued", step="Waiting in queue", progress=0)
            work_queue.put(job["id"])


# --------------------------------------------------------------------------- settings (.env)

def read_env():
    values = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def write_env(updates):
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []
    seen = set()
    for i, line in enumerate(lines):
        if "=" in line and not line.strip().startswith("#"):
            key = line.split("=", 1)[0].strip()
            if key in updates:
                lines[i] = f"{key}={updates[key]}"
                seen.add(key)
    for key, value in updates.items():
        if key not in seen:
            lines.append(f"{key}={value}")
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def mask(value):
    if not value:
        return ""
    return value[:4] + "•" * 8 + value[-4:] if len(value) > 10 else "•" * len(value)


def ffmpeg_ok():
    from shutil import which
    return bool(which("ffmpeg") and which("ffprobe"))


# --------------------------------------------------------------------------- YouTube links (yt-dlp)

YOUTUBE_URL = re.compile(r"^https?://(www\.|m\.|music\.)?(youtube\.com/(watch\?|shorts/|live/)|youtu\.be/)\S+$")
MAX_LINK_SECONDS = 4 * 3600
YTDLP_FORMAT = ("bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/"
                "bv*[height<=1080]+ba/b[height<=1080]/b")


def ytdlp_ok():
    try:
        import yt_dlp  # noqa: F401
        return True
    except ImportError:
        return False


def friendly_ytdlp_error(e):
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR:", "").strip()
    low = msg.lower()
    # Order matters: YouTube's "private" and "age" messages also mention signing in.
    if "private video" in low:
        return "This video is private."
    if "age" in low and ("confirm" in low or "restricted" in low):
        return "This video is age-restricted, so it cannot be downloaded without signing in. Upload the file instead."
    if "unavailable" in low or "not available" in low:
        return "This video is not available (removed, private or blocked in your country)."
    if "sign in" in low or "bot" in low:
        return ("YouTube blocked the download. Update the downloader with: python -m pip install -U yt-dlp "
                "— or download the video yourself and upload the file instead.")
    return msg[:300] or "Could not read this YouTube link."


def link_info(url):
    import yt_dlp
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "noplaylist": True, "skip_download": True}) as ydl:
        info = ydl.extract_info(url, download=False)
    if info.get("_type") == "playlist":
        raise ValueError("That is a playlist. Paste the link of one video.")
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        raise ValueError("Live streams can be clipped only after they end.")
    duration = info.get("duration") or 0
    if duration > MAX_LINK_SECONDS:
        raise ValueError("This video is longer than 4 hours. Please use a shorter video.")
    return {
        "title": info.get("title") or "YouTube video",
        "channel": info.get("uploader") or info.get("channel") or "",
        "duration": duration,
        "thumbnail": info.get("thumbnail") or "",
    }


def download_video(job_id, url, folder):
    """Download the YouTube video into the job folder. Progress goes from 0 to 25%."""
    import yt_dlp
    last = {"t": 0.0, "part": 0, "file": None}

    def hook(h):
        if h.get("status") == "downloading":
            if h.get("filename") != last["file"]:
                last["file"] = h.get("filename")
                last["part"] += 1
            total = h.get("total_bytes") or h.get("total_bytes_estimate") or 0
            pct = int(100 * h.get("downloaded_bytes", 0) / total) if total else 0
            if time.time() - last["t"] > 0.7:
                last["t"] = time.time()
                what = "video" if last["part"] <= 1 else "audio"
                update_job(job_id, progress=min(24, pct // 4) if last["part"] <= 1 else 24,
                           step=f"Downloading {what} from YouTube · {pct}%")

    opts = {
        "format": YTDLP_FORMAT, "merge_output_format": "mp4", "outtmpl": str(folder / "source.%(ext)s"),
        "noplaylist": True, "quiet": True, "no_warnings": True, "progress_hooks": [hook],
        "concurrent_fragment_downloads": 4, "retries": 5,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
    files = [p for p in folder.glob("source.*") if p.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov", ".m4v")]
    if not files:
        raise RuntimeError("The download finished but no video file was found.")
    video = max(files, key=lambda p: p.stat().st_size)
    return video.name, info.get("title")


# --------------------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "ClipSaathi/1.0"

    def log_message(self, fmt, *args):  # keep the terminal quiet
        pass

    # ---- helpers
    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def error(self, status, message):
        self.send_json({"error": message}, status)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 1_000_000:
            return {}
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return {}

    def send_file(self, path, download_name=None):
        size = path.stat().st_size
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        start, end = 0, size - 1
        rng = self.headers.get("Range")
        status = 200
        if rng:  # video players need byte ranges to seek
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                elif m.group(2):
                    start = max(0, size - int(m.group(2)))
                end = min(end, size - 1)
                if start > end:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                status = 206
        self.send_response(status)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download_name:
            from urllib.parse import quote
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(download_name)}")
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(path, "rb") as fh:
            fh.seek(start)
            remaining = end - start + 1
            try:
                while remaining > 0:
                    chunk = fh.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            except (ConnectionResetError, BrokenPipeError):
                pass  # the browser stopped this request (normal while seeking)

    # ---- routes
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        url = urlparse(self.path)
        path = unquote(url.path)
        qs = parse_qs(url.query)

        if path == "/api/status":
            env = read_env()
            return self.send_json({
                "ffmpeg": ffmpeg_ok(),
                "groq": bool(env.get("GROQ_API_KEY")),
                "gemini": bool(env.get("GEMINI_API_KEY")),
                "ytdlp": ytdlp_ok(),
                "queue": work_queue.qsize(),
            })
        if path == "/api/link-info":
            url = (qs.get("url") or [""])[0].strip()
            if not YOUTUBE_URL.match(url):
                return self.error(400, "Paste a YouTube video link, like https://www.youtube.com/watch?v=...")
            if not ytdlp_ok():
                return self.error(400, "YouTube links need one more install: python -m pip install yt-dlp — then restart ClipSaathi.")
            try:
                return self.send_json(link_info(url))
            except ValueError as e:
                return self.error(400, str(e))
            except Exception as e:  # noqa: BLE001
                return self.error(400, friendly_ytdlp_error(e))
        if path == "/api/settings":
            env = read_env()
            return self.send_json({
                "groq_key": mask(env.get("GROQ_API_KEY", "")),
                "gemini_key": mask(env.get("GEMINI_API_KEY", "")),
                "gemini_model": env.get("GEMINI_MODEL", "gemini-3.6-flash"),
                "groq_model": env.get("GROQ_MODEL", "whisper-large-v3"),
            })
        if path == "/api/jobs":
            jobs = [read_job(d.name) for d in JOBS.iterdir() if d.is_dir()]
            jobs = [j for j in jobs if j]
            jobs.sort(key=lambda j: j.get("created_at", 0), reverse=True)
            return self.send_json({"jobs": [
                {k: j.get(k) for k in ("id", "name", "status", "progress", "step", "created_at", "options", "error")}
                | {"clip_count": len(list((JOBS / j["id"] / "out").glob("*.mp4")))}
                for j in jobs
            ]})
        m = re.fullmatch(r"/api/jobs/([a-f0-9]{12})", path)
        if m:
            job = read_job(m.group(1))
            return self.send_json(job_view(job)) if job else self.error(404, "Job not found")
        m = re.fullmatch(r"/files/([a-f0-9]{12})/(.+)", path)
        if m:
            d = job_dir(m.group(1))
            if not d:
                return self.error(404, "Not found")
            target = (d / "out" / m.group(2)).resolve()
            if not str(target).startswith(str((d / "out").resolve())) or not target.is_file():
                return self.error(404, "Not found")
            return self.send_file(target, download_name=target.name if "download" in qs else None)

        # static website
        if path in ("/", ""):
            path = "/index.html"
        target = (WEB / path.lstrip("/")).resolve()
        if str(target).startswith(str(WEB.resolve())) and target.is_file():
            return self.send_file(target)
        return self.error(404, "Not found")

    def do_POST(self):
        url = urlparse(self.path)
        path = unquote(url.path)
        qs = {k: v[0] for k, v in parse_qs(url.query).items()}

        # Upload: the request body is the raw video file (streamed to disk, any size)
        if path == "/api/jobs":
            if not ffmpeg_ok():
                return self.error(400, "FFmpeg is not installed. Run: winget install Gyan.FFmpeg — then restart the app.")
            name = Path(qs.get("filename", "video.mp4")).name
            ext = Path(name).suffix.lower()
            if ext not in (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"):
                return self.error(400, "Please upload a video file (mp4, mov, mkv, webm, avi).")
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return self.error(400, "The file is empty.")
            job_id = uuid.uuid4().hex[:12]
            d = JOBS / job_id
            d.mkdir()
            video_name = f"source{ext}"
            remaining = length
            try:
                with open(d / video_name, "wb") as fh:
                    while remaining > 0:
                        chunk = self.rfile.read(min(4 * 1024 * 1024, remaining))
                        if not chunk:
                            break
                        fh.write(chunk)
                        remaining -= len(chunk)
            except (ConnectionResetError, BrokenPipeError):
                remaining = 1
            if remaining > 0:
                import shutil
                shutil.rmtree(d, ignore_errors=True)
                return self.error(400, "Upload was interrupted. Please try again.")
            job = {
                "id": job_id, "name": name, "video": video_name, "size": length,
                "options": clean_options(qs), "status": "queued", "step": "Waiting in queue",
                "progress": 0, "created_at": time.time(), "log": [], "error": None,
            }
            write_job(job)
            work_queue.put(job_id)
            return self.send_json(job_view(job), 201)

        if path == "/api/jobs/link":
            body = self.read_json()
            url = str(body.get("url", "")).strip()
            if not YOUTUBE_URL.match(url):
                return self.error(400, "Paste a YouTube video link, like https://www.youtube.com/watch?v=...")
            if not body.get("confirm"):
                return self.error(400, "Please confirm you own this video or have permission to use it.")
            if not ffmpeg_ok():
                return self.error(400, "FFmpeg is not installed. Run: winget install Gyan.FFmpeg — then restart the app.")
            if not ytdlp_ok():
                return self.error(400, "YouTube links need one more install: python -m pip install yt-dlp — then restart ClipSaathi.")
            job_id = uuid.uuid4().hex[:12]
            (JOBS / job_id).mkdir()
            title = str(body.get("title") or "YouTube video")[:150]
            job = {
                "id": job_id, "name": title, "video": None, "source_url": url, "size": 0,
                "options": clean_options(body), "status": "queued", "step": "Waiting in queue",
                "progress": 0, "created_at": time.time(), "log": [], "error": None,
            }
            write_job(job)
            work_queue.put(job_id)
            return self.send_json(job_view(job), 201)

        m = re.fullmatch(r"/api/jobs/([a-f0-9]{12})/rerender", path)
        if m:
            job = read_job(m.group(1))
            if not job:
                return self.error(404, "Job not found")
            if job["status"] in ("queued", "running"):
                return self.error(409, "This video is still being processed.")
            body = self.read_json()
            old_opts = job["options"]
            job["options"] = clean_options({**old_opts, **body})
            # Only the look changed? Then keep the same moments and just re-render them.
            same_moments = job["status"] == "done" and all(job["options"][k] == old_opts[k] for k in ("clips", "min", "max", "lang"))
            job.update(status="queued", step="Waiting in queue", progress=0, error=None, rerender=True, reuse_clips=same_moments)
            write_job(job)
            work_queue.put(job["id"])
            return self.send_json(job_view(job))

        if path == "/api/settings":
            body = self.read_json()
            updates = {}
            for field, key in (("groq_key", "GROQ_API_KEY"), ("gemini_key", "GEMINI_API_KEY")):
                value = str(body.get(field, "")).strip()
                if value and "•" not in value:
                    if not re.fullmatch(r"[\w\-.]{10,200}", value):
                        return self.error(400, f"That does not look like a valid {key}.")
                    updates[key] = value
            for field, key in (("gemini_model", "GEMINI_MODEL"), ("groq_model", "GROQ_MODEL")):
                value = str(body.get(field, "")).strip()
                if value:
                    if not re.fullmatch(r"[\w\-.]{3,80}", value):
                        return self.error(400, "Model names may only contain letters, numbers, - and .")
                    updates[key] = value
            if updates:
                write_env(updates)
            return self.send_json({"ok": True})

        return self.error(404, "Not found")

    def do_DELETE(self):
        m = re.fullmatch(r"/api/jobs/([a-f0-9]{12})", urlparse(self.path).path)
        if not m:
            return self.error(404, "Not found")
        job = read_job(m.group(1))
        if not job:
            return self.error(404, "Job not found")
        if job["status"] in ("queued", "running"):
            return self.error(409, "Wait until this video finishes before deleting it.")
        import shutil
        shutil.rmtree(JOBS / job["id"], ignore_errors=True)
        return self.send_json({"ok": True})


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    threading.Thread(target=worker, daemon=True).start()
    resume_unfinished()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    url = f"http://localhost:{PORT}"
    print(f"ClipSaathi is running at {url}  (press Ctrl+C to stop)")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
