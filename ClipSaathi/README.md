# ClipSaathi — long video ➜ 10 short clips with Hindi/English captions

Turns a podcast, class or vlog into vertical Reels/Shorts with word-by-word captions.

## Easiest way: the web app
After the one-time setup below, **double-click `Start ClipSaathi.bat`**
(or run `python server.py`). Your browser opens **http://localhost:8000**:

1. Click **Settings** and paste your free Groq key (and optionally a Gemini key)
2. Drag your video in, choose language, number of clips, caption style and layout
3. Click **Make clips** and watch the progress
4. Play each clip, **Copy caption**, **Download** — or change the style and click
   **Apply to all clips** to re-render the same moments in seconds

Keep the black window open while you use the app. Everything is saved in the `jobs` folder.

### Make clips from a YouTube link
Install the downloader once: `python -m pip install yt-dlp`, then restart ClipSaathi.
In the app choose **YouTube link**, paste the link, tick **"I own this video or have permission"**
and click **Make clips**. Use it for your own videos or ones you have permission to use.

If a link stops working with "YouTube blocked the download", update the downloader —
YouTube changes often and yt-dlp releases fixes quickly:
```
python -m pip install -U yt-dlp
```

## Command line (optional)
```
python clipper.py my_video.mp4
```

Output (in `my_video_clips/`):
- `01_<title>.mp4` … `10_<title>.mp4` — 1080×1920 clips with captions burned in
- `post_captions.txt` — title, caption and hashtags for each clip, ready to post
- `transcript.txt` — full transcript
- `clips.json`, `transcript.json` — data (re-running reuses the transcript, so it's fast)

Cost: **₹0** — uses FFmpeg (free), Groq Whisper free tier, Gemini free tier.

---

## Setup on Windows (one time, ~10 minutes)

**1. Install Python** — https://www.python.org/downloads/ → run the installer →
tick **"Add python.exe to PATH"** → Install.

**2. Install FFmpeg** — open **Command Prompt** and run:
```
winget install Gyan.FFmpeg
```
Close and reopen Command Prompt, then check: `ffmpeg -version`

**3. Install the one Python package** — in the ClipSaathi folder:
```
pip install requests
```

**4. Get free keys (no card needed)**
- Groq (speech to text): https://console.groq.com/keys → Create API Key
- Gemini (best moments + titles, optional): https://aistudio.google.com/apikey → Create API key

**5. Add the keys** — copy `.env.example` to `.env` and paste the keys:
```
copy .env.example .env
notepad .env
```

## Make clips

Open Command Prompt in the ClipSaathi folder (or VS Code terminal) and run:

```
python clipper.py "D:\videos\podcast.mp4"
```

Useful options:

| Option | What it does |
|---|---|
| `--clips 5` | number of clips (default 10) |
| `--lang hi` / `--lang en` | spoken language (default: auto-detect). Use `hi` for Hindi captions in Devanagari |
| `--min 15 --max 45` | clip length in seconds (default 20–60) |
| `--layout crop` | fill the screen (best for one person facing camera) |
| `--layout blur` | full video in the middle on a blurred background (default; best for podcasts/screens) |
| `--style yellow` / `green` / `box` / `white` | caption look |
| `--font "Arial Black"` | caption font (default Nirmala UI, built into Windows, supports Hindi) |
| `--no-captions` | clips without captions |
| `--keep-ass` | keep caption files to fix words by hand, then re-run |
| `--retranscribe` | ignore the saved transcript |

Example — Hindi podcast, 5 clips, yellow captions, full-screen crop:
```
python clipper.py podcast.mp4 --clips 5 --lang hi --layout crop --style yellow
```

Tip: change only the style/layout and run again — it reuses `transcript.json`, so it only re-renders.

---

## Free limits (enough for testing and first users)
- Groq Whisper free tier: about 2 hours of audio per hour and 8 hours per day.
  The script waits and retries automatically if you hit the limit.
- Gemini free tier: a few requests per minute — one request per video.
- Long videos are split into 20-minute audio parts automatically.

## Custom fonts
Put `.ttf` files in a `fonts` folder next to `clipper.py` and pass the font name, e.g.
download **Noto Sans Devanagari** or **Poppins** from Google Fonts, then
`--font "Noto Sans Devanagari"`.

## Offline mode (no Groq key)
`pip install faster-whisper`, leave `GROQ_API_KEY` empty. Works without internet,
but is slow on laptops without an NVIDIA graphics card.

## Troubleshooting
| Problem | Fix |
|---|---|
| `'ffmpeg' not found` | Install FFmpeg (step 2) and reopen the terminal |
| `Groq transcription failed (401)` | Wrong key in `.env` |
| `Gemini error ... model not found` | Put a current free model name in `GEMINI_MODEL` |
| Hindi letters look broken | Use `--font "Nirmala UI"` (Windows) or install Noto Sans Devanagari |
| Captions slightly off-time | Use `--lang hi` or `--lang en` instead of auto |

## Next steps (turning this into the SaaS)
1. Web upload page (React) + job queue (Node + Neon) + this script as the worker
2. Face-tracking crop with MediaPipe
3. Hinglish (Roman) caption option
4. Accounts and minutes-based plans
