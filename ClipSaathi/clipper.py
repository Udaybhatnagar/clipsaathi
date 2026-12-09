"""
ClipSaathi — turn one long video into short vertical clips with Hindi / English captions.

  python clipper.py my_video.mp4
  python clipper.py my_video.mp4 --clips 5 --lang hi --layout crop

Free stack:
  * FFmpeg                    cutting, 9:16 resize, burning captions
  * Groq Whisper (free tier)  speech -> text with word timings   (GROQ_API_KEY in .env)
  * Gemini (free tier)        picks the best moments + titles     (GEMINI_API_KEY in .env, optional)
  * faster-whisper            optional offline transcription when there is no Groq key

Only extra Python package needed: requests   (pip install requests)
"""

import argparse
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

try:
    import requests
except ImportError:
    sys.exit("Missing package. Run:  pip install requests")

HERE = Path(__file__).resolve().parent
GROQ_MAX_BYTES = 24 * 1024 * 1024  # Groq free tier accepts files up to 25 MB


# --------------------------------------------------------------------------- helpers

def log(msg):
    print(msg, flush=True)


def load_env():
    """Read KEY=VALUE lines from .env next to this script (no extra package needed)."""
    env_file = HERE / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def run(cmd, cwd=None):
    """Run a command; show FFmpeg's own error text if it fails."""
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        tail = "\n".join(result.stderr.strip().splitlines()[-15:])
        raise RuntimeError(f"Command failed: {' '.join(str(c) for c in cmd[:6])} ...\n{tail}")
    return result.stdout


def check_ffmpeg():
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            sys.exit(
                f"'{tool}' not found. Install FFmpeg first:\n"
                "  Windows:  winget install Gyan.FFmpeg   (then close and reopen the terminal)\n"
                "  Mac:      brew install ffmpeg"
            )


def probe(video):
    out = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(video)])
    info = json.loads(out)
    vstream = next((s for s in info["streams"] if s.get("codec_type") == "video"), None)
    has_audio = any(s.get("codec_type") == "audio" for s in info["streams"])
    if not vstream:
        sys.exit("This file has no video track.")
    if not has_audio:
        sys.exit("This video has no sound, so there is nothing to caption.")
    return {
        "duration": float(info["format"]["duration"]),
        "width": int(vstream["width"]),
        "height": int(vstream["height"]),
    }


def fmt_time(sec):
    m, s = divmod(int(sec), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def slugify(text, limit=40):
    # keep letters, numbers and Hindi vowel signs (U+0900-U+097F); drop punctuation
    text = re.sub(r"[^\w\s\u0900-\u097F-]", "", text, flags=re.UNICODE).replace("।", "").strip().lower()
    text = re.sub(r"[\s_-]+", "-", text)
    return text[:limit].strip("-") or "clip"


def request_with_retry(method, url, tries=5, **kwargs):
    """HTTP call that waits and retries when a free tier says 'too many requests'."""
    for attempt in range(tries):
        try:
            resp = requests.request(method, url, timeout=600, **kwargs)
        except requests.RequestException as e:
            if attempt == tries - 1:
                raise RuntimeError(f"Network error: {e}")
            time.sleep(5 * (attempt + 1))
            continue
        if resp.status_code in (429, 500, 502, 503, 504) and attempt < tries - 1:
            wait = resp.headers.get("retry-after")
            wait = float(wait) if wait and re.match(r"^\d+(\.\d+)?$", wait) else 15 * (attempt + 1)
            log(f"   server busy / free-tier limit reached, waiting {int(wait)}s and trying again...")
            time.sleep(min(wait, 120))
            continue
        return resp
    return resp


# --------------------------------------------------------------------------- 1. audio

def extract_audio(video, workdir):
    """Small mono MP3 (16 kHz, 32 kbps): about 14 MB per hour, ideal for Whisper."""
    audio = workdir / "audio.mp3"
    log("1/5  Extracting audio...")
    run(["ffmpeg", "-y", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k", str(audio)])
    if audio.stat().st_size <= GROQ_MAX_BYTES:
        return [(audio, 0.0)]
    # Too big for one request: split into 20-minute pieces and remember each piece's start time.
    log("     Long video — splitting audio into 20-minute parts")
    for old in workdir.glob("part_*.mp3"):
        old.unlink()
    run(["ffmpeg", "-y", "-i", str(audio), "-f", "segment", "-segment_time", "1200", "-c", "copy",
         str(workdir / "part_%03d.mp3")])
    parts, offset = [], 0.0
    for p in sorted(workdir.glob("part_*.mp3")):
        parts.append((p, offset))
        offset += float(json.loads(run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", str(p)]))["format"]["duration"])
    return parts


# --------------------------------------------------------------------------- 2. transcription

def transcribe_groq(parts, lang, api_key):
    base = os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
    model = os.environ.get("GROQ_MODEL", "whisper-large-v3")
    words, segments = [], []
    for i, (path, offset) in enumerate(parts, 1):
        log(f"2/5  Transcribing with Groq Whisper (part {i}/{len(parts)})...")
        data = [("model", model), ("response_format", "verbose_json"), ("temperature", "0"),
                ("timestamp_granularities[]", "word"), ("timestamp_granularities[]", "segment")]
        if lang in ("hi", "en"):
            data.append(("language", lang))
        resp = None
        for attempt in range(5):
            with open(path, "rb") as fh:
                resp = request_with_retry("POST", f"{base}/audio/transcriptions",
                                          headers={"Authorization": f"Bearer {api_key}"},
                                          data=data, files={"file": (path.name, fh, "audio/mpeg")}, tries=1)
            if resp.status_code == 429 and attempt < 4:
                wait = resp.headers.get("retry-after")
                wait = float(wait) if wait and re.match(r"^\d+(\.\d+)?$", wait) else 30 * (attempt + 1)
                log(f"     Groq free-tier limit reached, waiting {int(wait)}s...")
                time.sleep(min(wait, 300))
                continue
            break
        if resp.status_code != 200:
            try:
                msg = resp.json().get("error", {}).get("message", resp.text)
            except ValueError:
                msg = resp.text
            raise RuntimeError(f"Groq transcription failed ({resp.status_code}): {msg}")
        body = resp.json()
        for w in body.get("words") or []:
            text = (w.get("word") or "").strip()
            if text:
                words.append({"w": text, "s": round(w["start"] + offset, 2), "e": round(w["end"] + offset, 2)})
        for s in body.get("segments") or []:
            text = (s.get("text") or "").strip()
            if text:
                segments.append({"s": round(s["start"] + offset, 2), "e": round(s["end"] + offset, 2), "text": text})
    if not words and segments:
        words = words_from_segments(segments)
    return words, segments


def transcribe_local(audio_path, lang):
    """Offline fallback. Needs:  pip install faster-whisper   (slow on laptops without an NVIDIA GPU)."""
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        sys.exit(
            "No GROQ_API_KEY found in .env, and faster-whisper is not installed.\n"
            "Easiest: get a free key at https://console.groq.com/keys and put it in .env\n"
            "Offline option:  pip install faster-whisper"
        )
    size = os.environ.get("LOCAL_WHISPER_MODEL", "small")
    log(f"2/5  Transcribing on this computer with faster-whisper '{size}' (this can take a while)...")
    model = WhisperModel(size, device="auto", compute_type="int8")
    seg_iter, _ = model.transcribe(str(audio_path), language=None if lang == "auto" else lang, word_timestamps=True, vad_filter=True)
    words, segments = [], []
    for seg in seg_iter:
        segments.append({"s": round(seg.start, 2), "e": round(seg.end, 2), "text": seg.text.strip()})
        for w in seg.words or []:
            if w.word.strip():
                words.append({"w": w.word.strip(), "s": round(w.start, 2), "e": round(w.end, 2)})
        log(f"     {fmt_time(seg.end)} transcribed")
    return words, segments


def words_from_segments(segments):
    """If word timings are missing, spread each segment's words evenly over its time."""
    words = []
    for s in segments:
        parts = s["text"].split()
        if not parts:
            continue
        step = max(0.05, (s["e"] - s["s"]) / len(parts))
        for i, p in enumerate(parts):
            words.append({"w": p, "s": round(s["s"] + i * step, 2), "e": round(s["s"] + (i + 1) * step, 2)})
    return words


def sentences_from_words(words, max_len=12.0):
    """Group words into sentence-like segments (used when the transcript has none)."""
    segs, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        gap = words[i + 1]["s"] - w["e"] if i + 1 < len(words) else 9
        end_mark = re.search(r"[.!?।]$", w["w"])
        if end_mark or gap > 0.8 or (cur[-1]["e"] - cur[0]["s"]) > max_len:
            segs.append({"s": cur[0]["s"], "e": cur[-1]["e"], "text": " ".join(x["w"] for x in cur)})
            cur = []
    if cur:
        segs.append({"s": cur[0]["s"], "e": cur[-1]["e"], "text": " ".join(x["w"] for x in cur)})
    return segs


# --------------------------------------------------------------------------- 3. choosing moments

def pick_with_gemini(segments, n, min_len, max_len, duration, api_key):
    model = os.environ.get("GEMINI_MODEL", "gemini-3.6-flash")
    base = os.environ.get("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
    lines, total = [], 0
    for s in segments:
        line = f"[{s['s']:.1f}-{s['e']:.1f}] {s['text']}"
        total += len(line)
        if total > 300_000:  # keep the prompt a sensible size for very long videos
            break
        lines.append(line)
    prompt = f"""You are an expert short-form video editor for Indian creators (Instagram Reels, YouTube Shorts).
Below is a timestamped transcript (seconds) of a {fmt_time(duration)} video. It may be in Hindi, English or Hinglish.

Pick the {n} best moments to post as separate short clips. Each clip must:
- be between {min_len} and {max_len} seconds long
- start at the beginning of a sentence with a strong hook (question, bold claim, emotion, surprising fact, story)
- end at the end of a complete thought (no cut mid-sentence)
- make sense on its own without the rest of the video
- not overlap with other clips

Return ONLY a JSON array, best clip first, like:
[{{"start": 12.4, "end": 48.9, "title": "short catchy title (max 8 words, same language as the video)",
   "hook": "one line caption for the post", "hashtags": ["#tag1", "#tag2", "#tag3"],
   "score": 8, "reason": "why this will perform well"}}]

Transcript:
""" + "\n".join(lines)

    log(f"3/5  Asking Gemini ({model}) to pick the best {n} moments...")
    resp = request_with_retry(
        "POST", f"{base}/models/{model}:generateContent",
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        json={"contents": [{"parts": [{"text": prompt}]}],
              "generationConfig": {"responseMimeType": "application/json", "temperature": 0.4}},
    )
    if resp.status_code != 200:
        try:
            msg = resp.json().get("error", {}).get("message", resp.text)
        except ValueError:
            msg = resp.text
        raise RuntimeError(f"Gemini error ({resp.status_code}): {msg[:300]}")
    body = resp.json()
    parts = (body.get("candidates") or [{}])[0].get("content", {}).get("parts", [])
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    clips = json.loads(text)
    if isinstance(clips, dict):
        clips = clips.get("clips") or next((v for v in clips.values() if isinstance(v, list)), [])
    return clips


HOOK_WORDS = ("how", "why", "what", "secret", "mistake", "never", "always", "best", "worst", "truth", "money",
              "क्यों", "कैसे", "क्या", "सच", "गलती", "पैसा", "कभी", "सबसे", "राज़", "ज़रूर")


def pick_with_rules(segments, n, min_len, max_len, quiet=False):
    """Free fallback without AI: score windows by energy of speech and hook words."""
    if not quiet:
        log(f"3/5  Picking the best {n} moments with built-in rules (add GEMINI_API_KEY for smarter picks)...")
    target = (min_len + max_len) / 2
    candidates = []
    for i, first in enumerate(segments):
        text, end = [], first["s"]
        for seg in segments[i:]:
            if seg["e"] - first["s"] > max_len:
                break
            text.append(seg["text"])
            end = seg["e"]
        length = end - first["s"]
        if length < min_len:
            continue
        joined = " ".join(text)
        words = len(joined.split())
        score = words / max(length, 1)                                   # talking pace
        score += 1.5 * any(h in first["text"].lower() for h in HOOK_WORDS)  # strong opening
        score += 0.4 * joined.count("?") + 0.3 * joined.count("!")
        score -= abs(length - target) / max_len                          # prefer middle lengths
        candidates.append({"start": first["s"], "end": end, "score_raw": score,
                           "title": " ".join(first["text"].split()[:8]), "hook": first["text"][:120],
                           "hashtags": [], "reason": "Fast, clear speech with a strong opening line"})
    candidates.sort(key=lambda c: c["score_raw"], reverse=True)
    chosen = []
    for c in candidates:
        if all(c["end"] <= o["start"] or c["start"] >= o["end"] for o in chosen):
            chosen.append(c)
        if len(chosen) == n:
            break
    top = chosen[0]["score_raw"] if chosen else 1
    for c in chosen:
        c["score"] = max(1, min(10, round(10 * c.pop("score_raw") / top)))
    return chosen


def clean_clips(raw, segments, n, min_len, max_len, duration):
    """Validate AI output: snap to sentence edges, enforce lengths, remove overlaps."""
    starts = sorted({s["s"] for s in segments})
    ends = sorted({s["e"] for s in segments})
    out = []
    for c in raw:
        try:
            s, e = float(c["start"]), float(c["end"])
        except (KeyError, TypeError, ValueError):
            continue
        s = max(0.0, min(s, duration))
        e = max(0.0, min(e, duration))
        # snap start back to the nearest sentence start, end forward to the nearest sentence end
        s = max([x for x in starts if x <= s + 0.5] or [s])
        e = min([x for x in ends if x >= e - 0.5] or [e])
        if e - s > max_len + 5:
            e = s + max_len
        if e - s < min_len * 0.6:
            continue
        s, e = max(0.0, s - 0.15), min(duration, e + 0.35)  # tiny breathing room
        if any(not (e <= o["start"] or s >= o["end"]) for o in out):
            continue
        out.append({**c, "start": round(s, 2), "end": round(e, 2)})
        if len(out) == n:
            break
    return out


# --------------------------------------------------------------------------- 4. captions (ASS subtitles)

STYLES = {
    # name: (normal text colour, highlighted word colour, box behind text?)   colours are &HAABBGGRR
    "yellow": ("&H00FFFFFF", "&H0000E5FF", False),
    "green": ("&H00FFFFFF", "&H0066FF33", False),
    "box": ("&H00FFFFFF", "&H0000E5FF", True),
    "white": ("&H00FFFFFF", "&H00FFFFFF", False),
}


def ass_time(t):
    t = max(0.0, t)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def ass_escape(text):
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")")


def build_ass(words, clip_start, clip_end, font, style, margin_v, max_words=3, max_chars=20):
    normal, hi, boxed = STYLES.get(style, STYLES["yellow"])
    border_style = 3 if boxed else 1
    back = "&H99000000" if boxed else "&H80000000"
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},84,{normal},{normal},&H00000000,{back},-1,0,0,0,100,100,0,0,{border_style},6,2,2,70,70,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    inside = [w for w in words if w["e"] > clip_start and w["s"] < clip_end]
    # group into short caption lines (2-3 words), breaking on pauses and sentence ends
    groups, cur = [], []
    for i, w in enumerate(inside):
        cur.append(w)
        nxt = inside[i + 1] if i + 1 < len(inside) else None
        chars = sum(len(x["w"]) + 1 for x in cur)
        if (not nxt or len(cur) >= max_words or chars >= max_chars
                or nxt["s"] - w["e"] > 0.6 or re.search(r"[.!?।,]$", w["w"])):
            groups.append(cur)
            cur = []
    lines = []
    for gi, group in enumerate(groups):
        next_start = groups[gi + 1][0]["s"] if gi + 1 < len(groups) else group[-1]["e"] + 0.4
        for wi, w in enumerate(group):
            start = w["s"] - clip_start
            end = (group[wi + 1]["s"] if wi + 1 < len(group) else min(next_start, w["e"] + 0.5)) - clip_start
            if end <= start:
                end = start + 0.08
            parts = []
            for k, x in enumerate(group):
                word = ass_escape(x["w"])
                parts.append(f"{{\\c{hi}\\fscx108\\fscy108}}{word}{{\\c{normal}\\fscx100\\fscy100}}" if k == wi else word)
            lines.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Cap,,0,0,0,,{' '.join(parts)}")
    return head + "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- 5. rendering

def default_font(lang):
    if platform.system() == "Windows":
        return "Nirmala UI"  # built into Windows 10/11, supports Hindi (Devanagari) and English
    return "Noto Sans Devanagari"


def render_clip(video, info, clip, idx, outdir, words, args):
    start, end = clip["start"], clip["end"]
    length = end - start
    name = f"{idx:02d}_{slugify(clip.get('title', ''))}"
    landscape = info["width"] / info["height"] > 9 / 16 + 0.01

    if args.layout == "blur" and landscape:
        # whole video in the middle, blurred copy filling the background
        graph = ("[0:v]split[a][b];"
                 "[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=25:3[bg];"
                 "[b]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2")
        margin_v = 330
    else:
        # fill the screen, cut the sides (best for one person talking to camera)
        graph = "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920"
        margin_v = 420

    if args.no_captions:
        graph += ",setsar=1[v]"
    else:
        ass_name = f"captions_{idx:02d}.ass"  # plain ASCII name: safest for FFmpeg on Windows
        (outdir / ass_name).write_text(build_ass(words, start, end, args.font, args.style, margin_v), encoding="utf-8")
        fontsdir = ":fontsdir=_fonts" if (outdir / "_fonts").exists() else ""
        # shaping=complex is required for correct Hindi (Devanagari) vowel signs
        graph += f",ass=filename={ass_name}:shaping=complex{fontsdir},setsar=1[v]"

    cmd = ["ffmpeg", "-y", "-ss", f"{start:.2f}", "-i", str(video.resolve()), "-t", f"{length:.2f}",
           "-filter_complex", graph, "-map", "[v]", "-map", "0:a:0",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", f"{name}.mp4"]
    run(cmd, cwd=outdir)  # run inside the output folder so subtitle paths never need escaping
    if not args.keep_ass and not args.no_captions:
        (outdir / f"captions_{idx:02d}.ass").unlink(missing_ok=True)
    return f"{name}.mp4"


# --------------------------------------------------------------------------- main

def main():
    for stream in (sys.stdout, sys.stderr):  # show Hindi text safely in the Windows terminal
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    load_env()
    ap = argparse.ArgumentParser(description="Turn a long video into short captioned vertical clips.")
    ap.add_argument("video", help="path to the long video (mp4, mov, mkv...)")
    ap.add_argument("--clips", type=int, default=10, help="how many clips to make (default 10)")
    ap.add_argument("--lang", choices=["auto", "hi", "en"], default="auto", help="spoken language: hi, en or auto")
    ap.add_argument("--min", type=int, default=20, help="shortest clip in seconds (default 20)")
    ap.add_argument("--max", type=int, default=60, help="longest clip in seconds (default 60)")
    ap.add_argument("--layout", choices=["blur", "crop"], default="blur", help="blur = full frame on blurred background, crop = fill screen")
    ap.add_argument("--style", choices=list(STYLES), default="yellow", help="caption style")
    ap.add_argument("--font", default=None, help="caption font name (default: Nirmala UI on Windows)")
    ap.add_argument("--out", default=None, help="output folder (default: <video name>_clips)")
    ap.add_argument("--no-captions", action="store_true", help="make clips without captions")
    ap.add_argument("--retranscribe", action="store_true", help="ignore the saved transcript and transcribe again")
    ap.add_argument("--keep-ass", action="store_true", help="keep the .ass caption files (to edit captions by hand)")
    ap.add_argument("--reuse-clips", action="store_true", help="re-render the same moments as last time (only change style/layout)")
    args = ap.parse_args()

    check_ffmpeg()
    video = Path(args.video)
    if not video.exists():
        sys.exit(f"Video not found: {video}")
    if args.min >= args.max:
        sys.exit("--min must be smaller than --max")
    args.font = args.font or default_font(args.lang)

    outdir = Path(args.out) if args.out else video.with_name(f"{video.stem}_clips")
    outdir.mkdir(parents=True, exist_ok=True)
    workdir = outdir / "_work"
    workdir.mkdir(exist_ok=True)
    fonts_src = HERE / "fonts"
    if fonts_src.exists() and any(fonts_src.iterdir()):
        shutil.copytree(fonts_src, outdir / "_fonts", dirs_exist_ok=True)

    info = probe(video)
    log(f"Video: {video.name} · {fmt_time(info['duration'])} · {info['width']}x{info['height']}")
    started = time.time()

    # ---- transcript (saved, so re-running only re-renders) ----
    transcript_file = outdir / "transcript.json"
    if transcript_file.exists() and not args.retranscribe:
        log("1-2/5  Using saved transcript (add --retranscribe to redo it)")
        data = json.loads(transcript_file.read_text(encoding="utf-8"))
        words, segments = data["words"], data["segments"]
    else:
        parts = extract_audio(video, workdir)
        groq_key = os.environ.get("GROQ_API_KEY", "").strip()
        if groq_key:
            words, segments = transcribe_groq(parts, args.lang, groq_key)
        else:
            words, segments = transcribe_local(workdir / "audio.mp3", args.lang)
        if not segments:
            segments = sentences_from_words(words)
        transcript_file.write_text(json.dumps({"words": words, "segments": segments}, ensure_ascii=False, indent=1), encoding="utf-8")
        (outdir / "transcript.txt").write_text(
            "\n".join(f"[{fmt_time(s['s'])}] {s['text']}" for s in segments), encoding="utf-8")
    if not words:
        sys.exit("No speech was found in this video.")
    log(f"     {len(words)} words transcribed")

    # ---- choose moments (or reuse last time's) ----
    clips_file = outdir / "clips.json"
    if args.reuse_clips and clips_file.exists():
        clips = [{k: v for k, v in c.items() if k != "file"} for c in json.loads(clips_file.read_text(encoding="utf-8"))]
        log(f"3/5  Re-using the same {len(clips)} moments as last time")
    else:
        clips = choose_moments(args, info, segments)

    # ---- render ----
    render_all(video, info, clips, outdir, words, args)
    finish(outdir, workdir, clips, started)


def choose_moments(args, info, segments):
    n = max(1, min(args.clips, int(info["duration"] // args.min)))
    raw = None
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if gemini_key:
        try:
            raw = pick_with_gemini(segments, n, args.min, args.max, info["duration"], gemini_key)
        except Exception as e:  # never stop the whole job because the AI step failed
            log(f"     Gemini did not work ({e}). Using built-in rules instead.")
    if not raw:
        raw = pick_with_rules(segments, n, args.min, args.max)
    clips = clean_clips(raw, segments, n, args.min, args.max, info["duration"])
    if len(clips) < n:  # top up with rule-based picks if the AI returned too few valid clips
        extra = clean_clips(pick_with_rules(segments, n * 2, args.min, args.max, quiet=True), segments, n * 2, args.min, args.max, info["duration"])
        for c in extra:
            if len(clips) >= n:
                break
            if all(c["end"] <= o["start"] or c["start"] >= o["end"] for o in clips):
                clips.append(c)
    if not clips:
        sys.exit(f"Could not find any {args.min}-{args.max}s moments. Try a lower --min.")
    return clips


def render_all(video, info, clips, outdir, words, args):
    log(f"4/5  Rendering {len(clips)} vertical clips{'' if args.no_captions else ' with captions'}...")
    for i, clip in enumerate(clips, 1):
        t0 = time.time()
        clip["file"] = render_clip(video, info, clip, i, outdir, words, args)
        log(f"     [{i}/{len(clips)}] {clip['file']}  ({fmt_time(clip['start'])}–{fmt_time(clip['end'])}, "
            f"score {clip.get('score', '-')}/10, {time.time() - t0:.0f}s)")



def finish(outdir, workdir, clips, started):
    log("5/5  Writing clips.json and post captions...")
    (outdir / "clips.json").write_text(json.dumps(clips, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = []
    for i, c in enumerate(clips, 1):
        lines += [f"#{i}  {c.get('title', '')}", f"File: {c['file']}",
                  f"Time: {fmt_time(c['start'])} – {fmt_time(c['end'])}  ({c['end'] - c['start']:.0f}s)  Score: {c.get('score', '-')}/10",
                  f"Caption: {c.get('hook', '')}", f"Hashtags: {' '.join(c.get('hashtags') or [])}",
                  f"Why: {c.get('reason', '')}", ""]
    (outdir / "post_captions.txt").write_text("\n".join(lines), encoding="utf-8")
    shutil.rmtree(workdir, ignore_errors=True)
    shutil.rmtree(outdir / "_fonts", ignore_errors=True)

    log(f"\nDone in {fmt_time(time.time() - started)}. Your clips are in: {outdir.resolve()}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\nStopped.")
    except RuntimeError as e:
        sys.exit(f"\nError: {e}")
