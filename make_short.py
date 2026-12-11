"""Jarvis Shorts maker.

Each run: find the best new clip from your streamers (or the next link in queue.txt), turn it into a
vertical YouTube Short with a hook title and big captions, publish it as a GitHub release, and send it to
your phone through ntfy. Run by GitHub Actions 3 times a day (see .github/workflows/shorts.yml).

Local test:  python make_short.py --file some_clip.mp4 --name "Kai Cenat" --no-publish
"""
import argparse, datetime as dt, json, os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
CFG = json.loads((ROOT / "config.json").read_text())
STATE_FILE, QUEUE_FILE = ROOT / "state.json", ROOT / "queue.txt"
OUT = ROOT / "out"
FONTS = ROOT / "fonts"
W, H = 1080, 1920
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def log(*a):
    print(*a, flush=True)


def env(k, d=""):
    return os.environ.get(k, d).strip()


# ---------------------------------------------------------------- state

def load_state():
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {"used": [], "turn": 0, "made": 0}


def save_state(st):
    st["used"] = st["used"][-800:]
    STATE_FILE.write_text(json.dumps(st, indent=1) + "\n")


# ---------------------------------------------------------------- finding clips

def since_iso(hours):
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


_twitch_token = None


def twitch_headers():
    global _twitch_token
    cid, sec = env("TWITCH_CLIENT_ID"), env("TWITCH_CLIENT_SECRET")
    if not cid or not sec:
        raise RuntimeError("TWITCH_CLIENT_ID / TWITCH_CLIENT_SECRET not set")
    if not _twitch_token:
        r = requests.post("https://id.twitch.tv/oauth2/token", timeout=20,
                          params={"client_id": cid, "client_secret": sec, "grant_type": "client_credentials"})
        r.raise_for_status()
        _twitch_token = r.json()["access_token"]
    return {"Client-Id": cid, "Authorization": f"Bearer {_twitch_token}"}


def twitch_clips(handle, hours):
    h = twitch_headers()
    u = requests.get("https://api.twitch.tv/helix/users", headers=h, params={"login": handle}, timeout=20)
    u.raise_for_status()
    users = u.json().get("data") or []
    if not users:
        raise RuntimeError(f"no Twitch channel called {handle}")
    r = requests.get("https://api.twitch.tv/helix/clips", headers=h, timeout=20, params={
        "broadcaster_id": users[0]["id"], "started_at": since_iso(hours), "first": 30})
    r.raise_for_status()
    skip = set(CFG.get("skip_twitch_game_ids", []))
    return [{"id": "tw:" + c["id"], "url": c["url"], "title": c["title"], "views": c["view_count"],
             "duration": c["duration"], "platform": "Twitch", "handle": handle}
            for c in r.json().get("data") or [] if str(c.get("game_id")) not in skip]


def kick_get(url):
    try:
        from curl_cffi import requests as creq  # looks like a real browser, which Kick needs
        r = creq.get(url, impersonate="chrome", timeout=25)
    except ImportError:
        r = requests.get(url, headers={"User-Agent": UA, "Accept": "application/json"}, timeout=25)
    if r.status_code != 200:
        raise RuntimeError(f"Kick answered {r.status_code}")
    return r.json()


def kick_clips(handle, hours):
    out = []
    for span in ("day", "week"):
        d = kick_get(f"https://kick.com/api/v2/channels/{handle}/clips?sort=view&time={span}")
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)
        for c in d.get("clips") or []:
            try:
                made = dt.datetime.fromisoformat(c["created_at"].replace("Z", "+00:00"))
            except Exception:
                made = dt.datetime.now(dt.timezone.utc)
            if made < cutoff:
                continue
            cat = c.get("category") or {}
            cat_txt = f"{cat.get('name', '')} {cat.get('slug', '')} {cat.get('parent_category', '')}".lower()
            if any(k in cat_txt for k in CFG.get("skip_categories", [])):
                continue
            out.append({"id": "kick:" + c["id"], "url": f"https://kick.com/{handle}/clips/{c['id']}",
                        "stream": c.get("video_url") or c.get("clip_url"), "title": c.get("title") or "",
                        "views": c.get("view_count") or c.get("views") or 0, "duration": c.get("duration") or 0,
                        "platform": "Kick", "handle": handle})
        if out:
            break
    return out


def youtube_moments(handle, hours, max_s):
    """Most-replayed moment of the channel's latest streams (YouTube's 'heatmap')."""
    import yt_dlp
    opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "playlistend": 3}
    with yt_dlp.YoutubeDL(opts) as y:
        lst = y.extract_info(f"https://www.youtube.com/{handle}/streams", download=False)
    out = []
    for e in (lst.get("entries") or [])[:3]:
        vid = e.get("id")
        if not vid:
            continue
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as y:
            info = y.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False)
        ts = info.get("release_timestamp") or info.get("timestamp")
        if ts and time.time() - ts > hours * 3600 * 2:
            continue
        heat = [p for p in (info.get("heatmap") or []) if p.get("start_time", 0) > (info.get("duration") or 0) * 0.02]
        heat.sort(key=lambda p: -p.get("value", 0))
        for p in heat[:3]:
            mid = (p["start_time"] + p["end_time"]) / 2
            start = max(0, mid - max_s * 0.55)
            out.append({"id": f"yt:{vid}:{int(start // 30)}", "url": f"https://www.youtube.com/watch?v={vid}",
                        "section": (start, start + max_s), "title": info.get("title") or "",
                        "views": int((info.get("view_count") or 0) * p.get("value", 0)), "duration": max_s,
                        "platform": "YouTube", "handle": handle})
    return out


def parse_time(s):
    n = 0.0
    for part in s.split(":"):
        n = n * 60 + float(part)
    return n


def from_queue(used):
    if not QUEUE_FILE.exists():
        return None, None
    lines = QUEUE_FILE.read_text().splitlines()
    for i, raw in enumerate(lines):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name = ""
        if "|" in line:
            line, name = [x.strip() for x in line.split("|", 1)]
        m = re.match(r"(\S+)(?:\s+(\d[\d:.]*)\s*-\s*(\d[\d:.]*))?", line)
        url = m.group(1)
        clip = {"id": "q:" + url + (f":{m.group(2)}" if m.group(2) else ""), "url": url, "title": "", "views": 0,
                "platform": "Kick" if "kick.com" in url else "Twitch" if "twitch.tv" in url else "YouTube" if "youtu" in url else "",
                "handle": "", "name": name}
        if m.group(2):
            clip["section"] = (parse_time(m.group(2)), parse_time(m.group(3)))
        rest = lines[:i] + lines[i + 1:]
        return clip, rest
    return None, None


def banned(text):
    """Gambling clips get Shorts removed (YouTube bans promoting unapproved casinos), so skip them."""
    t = f" {text.lower()} "
    return any(w in t for w in CFG.get("skip_words", []))


def find_clip(st):
    q, rest = from_queue(st["used"])
    if q:
        log("Using the next link from queue.txt:", q["url"])
        return q, rest
    streamers = CFG["streamers"]
    n = len(streamers)
    errors = []
    for k in range(n):  # take turns between streamers so the channel stays varied
        s = streamers[(st.get("turn", 0) + k) % n]
        cands = []
        for src in s["sources"]:
            try:
                if src["platform"] == "twitch":
                    cands += twitch_clips(src["handle"], CFG["lookback_hours"])
                elif src["platform"] == "kick":
                    cands += kick_clips(src["handle"], CFG["lookback_hours"])
                elif src["platform"] == "youtube":
                    cands += youtube_moments(src["handle"], CFG["lookback_hours"], CFG["max_seconds"])
            except Exception as e:
                errors.append(f"{s['name']} ({src['platform']}): {e}")
                log("  skip", errors[-1])
        cands = [c for c in cands if c["id"] not in st["used"] and c["views"] >= CFG["min_views"]
                 and c["duration"] >= CFG["min_seconds"] and not banned(c.get("title", ""))]
        log(f"{s['name']}: {len(cands)} new clip(s)")
        if cands:
            best = max(cands, key=lambda c: c["views"])
            best["name"] = s["name"]
            st["turn"] = (st.get("turn", 0) + k + 1) % n
            return best, None
    return None, errors


# ---------------------------------------------------------------- download & transcribe

def run(cmd, **kw):
    log("$", " ".join(str(c) for c in cmd)[:300])
    return subprocess.run(cmd, check=True, **kw)


def download(clip, work):
    dest = work / "src.mp4"
    if clip.get("stream") and clip["platform"] == "Kick":
        try:
            run(["ffmpeg", "-y", "-loglevel", "error", "-user_agent", UA, "-i", clip["stream"], "-c", "copy", str(dest)])
            return dest
        except Exception as e:
            log("direct Kick download failed, trying yt-dlp:", e)
    import yt_dlp
    opts = {"outtmpl": str(work / "src.%(ext)s"), "quiet": True, "no_warnings": True, "merge_output_format": "mp4",
            "format": "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080]/bv*+ba/b", "noplaylist": True}
    if clip.get("section"):
        a, b = clip["section"]
        opts["download_ranges"] = yt_dlp.utils.download_range_func([], [(a, b)])
        opts["force_keyframes_at_cuts"] = True
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(clip["url"], download=True)
        clip["title"] = clip.get("title") or info.get("title") or ""
        if not clip.get("name"):
            clip["name"] = info.get("uploader") or info.get("channel") or info.get("creator") or ""
        if not clip.get("handle"):
            clip["handle"] = info.get("uploader_id") or ""
    files = sorted(work.glob("src.*"), key=lambda p: p.stat().st_size, reverse=True)
    if not files:
        raise RuntimeError("download produced no file")
    if files[0].suffix != ".mp4":
        run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(files[0]), "-c", "copy", str(dest)])
        return dest
    return files[0]


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration",
                        "-of", "json", str(path)], capture_output=True, text=True, check=True)
    d = json.loads(r.stdout)
    v = next((s for s in d["streams"] if s.get("codec_type") == "video"), None)
    a = any(s.get("codec_type") == "audio" for s in d["streams"])
    if not v:
        raise RuntimeError("the clip has no video")
    return {"w": v["width"], "h": v["height"], "dur": float(d["format"].get("duration") or 0), "audio": a}


def transcribe(path):
    """Word-by-word timings for the captions. Returns [] if speech recognition isn't available."""
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        log("faster-whisper not installed: no captions")
        return []
    import numpy as np
    try:
        raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000",
                              "-f", "f32le", "-"], capture_output=True, check=True).stdout
        audio = np.frombuffer(raw, dtype=np.float32)
        model = WhisperModel(CFG.get("whisper_model", "base.en"), device="cpu", compute_type="int8")
        segs, _ = model.transcribe(audio, word_timestamps=True, vad_filter=True, beam_size=1)
        words = []
        for s in segs:
            for w in s.words or []:
                t = w.word.strip()
                if t:
                    words.append({"t": t, "s": float(w.start), "e": float(w.end)})
        return words
    except Exception as e:
        log("speech recognition failed, no captions:", e)
        return []


# ---------------------------------------------------------------- AI packaging (hook, title, best part)

def package(clip, words, dur):
    tx = " ".join(f"[{w['s']:.0f}s] {w['t']}" if i % 12 == 0 else w["t"] for i, w in enumerate(words))[:6000]
    name = clip.get("name") or "the streamer"
    fallback = {"hook": (clip.get("title") or f"{name} can't believe this").upper()[:60],
                "title": f"{clip.get('title') or name + ' moment'} #shorts"[:95], "description": "", "hashtags": [],
                "start": 0, "end": min(dur, CFG["max_seconds"])}
    key = env("GROQ_API_KEY")
    if not key:
        log("GROQ_API_KEY not set: using the clip's own title")
        return fallback
    prompt = f"""Package this livestream clip as a YouTube Short that hooks viewers in the first second.

Streamer: {name}
Clip title (from the platform): {clip.get('title') or '(none)'}
Clip length: {dur:.0f}s. The Short must be {CFG['min_seconds']}-{CFG['max_seconds']}s long.
Transcript with rough timestamps:
{tx or '(no speech detected)'}

Return JSON with:
- "hook": the on-screen text shown for the whole video. Max 7 words. Creates curiosity or shock about what is
  about to happen (e.g. "HE DID NOT SEE THIS COMING", "{name.upper()} LOST IT"). Must be true to the clip.
- "title": YouTube title, max 70 characters, includes "{name}", curiosity-driven, may end with one emoji.
- "description": 1-2 short lines describing the moment.
- "hashtags": 3-5 relevant hashtags (strings starting with #), e.g. the streamer's name.
- "start", "end": seconds for the funniest/most dramatic self-contained part, at most {CFG['max_seconds']}s long,
  starting just before the setup and ending right after the payoff. Use 0 and {min(dur, CFG['max_seconds']):.0f}
  if the whole clip works.

Rules: if the clip is mainly gambling/casino/slots, reply with {{"skip": true}}. Never invent events that don't happen in the clip, never claim crimes, deaths, arrests, injuries or
scandals that aren't plainly shown, no slurs, no sexual content about real people. Exaggerated reactions are fine;
fake news is not."""
    for attempt in range(3):
        try:
            r = requests.post("https://api.groq.com/openai/v1/chat/completions", timeout=60,
                              headers={"Authorization": f"Bearer {key}"},
                              json={"model": env("GROQ_MODEL") or "openai/gpt-oss-120b",
                                    "messages": [{"role": "user", "content": prompt}],
                                    "response_format": {"type": "json_object"}, "temperature": 0.8})
            if r.status_code == 429:
                time.sleep(10 * (attempt + 1))
                continue
            r.raise_for_status()
            p = json.loads(r.json()["choices"][0]["message"]["content"])
            if p.get("skip") is True:
                out = dict(fallback)
                out["skip"] = True
                return out
            out = dict(fallback)
            for k in ("hook", "title", "description"):
                if isinstance(p.get(k), str) and p[k].strip():
                    out[k] = p[k].strip()
            if isinstance(p.get("hashtags"), list):
                out["hashtags"] = [h if h.startswith("#") else "#" + h for h in p["hashtags"] if isinstance(h, str)][:5]
            try:
                s, e = float(p.get("start", 0)), float(p.get("end", dur))
                s = max(0.0, min(s, dur - CFG["min_seconds"]))
                e = min(dur, max(e, s + CFG["min_seconds"]), s + CFG["max_seconds"])
                out["start"], out["end"] = s, e
            except Exception:
                pass
            return out
        except Exception as ex:
            log("AI packaging failed:", ex)
            time.sleep(3)
    return fallback


# ---------------------------------------------------------------- rendering

def ass_text(s):
    s = "".join(ch for ch in s if ord(ch) < 0x2000 or 0x2010 <= ord(ch) <= 0x206F)  # drop emoji (font can't draw them)
    return s.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", " ").strip()


def ts(t):
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def font_name():
    return "Anton" if (FONTS / "Anton-Regular.ttf").exists() else "DejaVu Sans"


def make_ass(path, hook, words, credit, length, video_top, video_bottom):
    f = font_name()
    big = 96 if f == "Anton" else 78
    cap = 104 if f == "Anton" else 84
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Hook,{f},{big},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,1,0,1,7,3,2,70,70,{H - video_top + 40},1
Style: Cap,{f},{cap},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,8,4,8,60,60,{video_bottom + 80},1
Style: Credit,DejaVu Sans,34,&H00E0E0E0,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,3,0,8,40,40,{video_bottom + 12},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = [f"Dialogue: 2,{ts(0)},{ts(length)},Hook,,0,0,0,,{{\\fad(150,0)}}{ass_text(hook).upper()}"]
    if credit:
        ev.append(f"Dialogue: 1,{ts(0)},{ts(length)},Credit,,0,0,0,,{ass_text(credit)}")
    # captions: 1-3 words at a time, the word being said turns yellow
    chunks, cur = [], []
    for w in words:
        if cur and (len(cur) >= 3 or w["s"] - cur[-1]["e"] > 0.6 or w["e"] - cur[0]["s"] > 1.4):
            chunks.append(cur)
            cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)
    for ci, ch in enumerate(chunks):
        end_chunk = chunks[ci + 1][0]["s"] if ci + 1 < len(chunks) else ch[-1]["e"] + 0.4
        end_chunk = min(end_chunk, ch[-1]["e"] + 0.6)
        for wi, w in enumerate(ch):
            s = w["s"]
            e = ch[wi + 1]["s"] if wi + 1 < len(ch) else end_chunk
            if e <= s:
                continue
            parts = []
            for k, x in enumerate(ch):
                t = ass_text(x["t"]).upper()
                parts.append("{\\c&H00F7FF&}" + t + "{\\c&HFFFFFF&}" if k == wi else t)
            pop = "{\\fscx108\\fscy108\\t(0,90,\\fscx100\\fscy100)}" if wi == 0 else ""
            ev.append(f"Dialogue: 0,{ts(s)},{ts(min(e, length))},Cap,,0,0,0,,{pop}{' '.join(parts)}")
    Path(path).write_text(head + "\n".join(ev) + "\n", encoding="utf-8")


def render(src, info, pack, words, credit, dest):
    s, e = pack["start"], pack["end"]
    length = e - s
    words = [{"t": w["t"], "s": w["s"] - s, "e": w["e"] - s} for w in words if w["s"] >= s - 0.05 and w["e"] <= e + 0.3]
    vertical = info["h"] > info["w"] * 1.2
    if vertical:  # already portrait: fill the screen
        filt = f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1[base]"
        top, bottom = 470, 1300
    else:  # landscape stream: crop to 4:3 so faces are bigger, put it in the middle over a blurred copy
        cw = min(info["w"], int(info["h"] * 4 / 3)) // 2 * 2
        fg_h = int(round(W * info["h"] / cw / 2)) * 2
        y = (H - fg_h) // 2 - 40
        top, bottom = y, y + fg_h
        filt = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=24:2,eq=brightness=-0.18[bg];"
                f"[0:v]crop={cw}:ih,scale={W}:{fg_h},setsar=1[fg];[bg][fg]overlay=0:{y}[base]")
    ass = dest.parent / "subs.ass"
    make_ass(ass, pack["hook"], words, credit, length, top, bottom)
    fontsdir = str(FONTS) if FONTS.exists() else "/usr/share/fonts"
    filt += f";[base]ass={ass.name}:fontsdir={fontsdir},fps=30,format=yuv420p[v]"
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{s:.2f}", "-t", f"{length:.2f}", "-i", str(src)]
    if not info["audio"]:
        cmd += ["-f", "lavfi", "-t", f"{length:.2f}", "-i", "anullsrc=r=44100:cl=stereo"]
    cmd += ["-filter_complex", filt, "-map", "[v]", "-map", "0:a:0" if info["audio"] else "1:a:0",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-maxrate", "8M", "-bufsize", "12M",
            "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11",
            "-movflags", "+faststart", "-shortest", str(dest)]
    run(cmd, cwd=str(dest.parent))


# ---------------------------------------------------------------- publishing

def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "short"


def publish(video, meta):
    repo = env("GITHUB_REPOSITORY")
    tag = f"short-{dt.datetime.utcnow():%Y%m%d-%H%M}-{slug(meta['name'])}"
    name = f"{slug(meta['name'])}-{dt.datetime.utcnow():%m%d%H%M}.mp4"
    final = video.with_name(name)
    shutil.copy(video, final)
    notes = f"**Title:** {meta['title']}\n\n**Description:**\n\n{meta['description_full']}\n\nSource: {meta['url']}"
    run(["gh", "release", "create", tag, str(final), "--title", meta["title"][:100], "--notes", notes])
    url = f"https://github.com/{repo}/releases/download/{tag}/{name}"
    page = f"https://github.com/{repo}/releases/tag/{tag}"
    # keep only the newest 40 Shorts so the repo stays tidy
    try:
        r = subprocess.run(["gh", "release", "list", "--limit", "200", "--json", "tagName,createdAt"], capture_output=True,
                           text=True, check=True)
        rel = sorted([x for x in json.loads(r.stdout) if x["tagName"].startswith("short-")], key=lambda x: x["createdAt"])
        for x in rel[:-40]:
            subprocess.run(["gh", "release", "delete", x["tagName"], "--yes", "--cleanup-tag"], check=False)
    except Exception as e:
        log("cleanup skipped:", e)
    return url, page


def notify(title, message, url=None, page=None, priority=4):
    topic = env("NTFY_TOPIC")
    if not topic:
        log("NTFY_TOPIC not set: no phone notification")
        return
    body = {"topic": topic, "title": title, "message": message[:3800], "priority": priority, "tags": ["movie_camera"]}
    if url:
        body.update({"attach": url, "click": page or url,
                     "actions": [{"action": "view", "label": "Get video", "url": url},
                                 {"action": "view", "label": "Open YouTube", "url": "https://studio.youtube.com"}]})
    try:
        requests.post(env("NTFY_SERVER") or "https://ntfy.sh", json=body, timeout=20).raise_for_status()
    except Exception as e:
        log("ntfy failed:", e)


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", help="make a Short from this local video instead of finding a clip")
    ap.add_argument("--name", default="", help="streamer name, with --file")
    ap.add_argument("--no-publish", action="store_true")
    ap.add_argument("--no-captions", action="store_true")
    a = ap.parse_args()

    st = load_state()
    OUT.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="short-"))
    rest = None
    if a.file:
        clip = {"id": "file:" + a.file, "url": a.file, "title": Path(a.file).stem, "name": a.name, "platform": "", "handle": ""}
        src = Path(a.file)
    else:
        clip, rest = find_clip(st)
        if not clip:
            msg = "No new clips from your streamers right now. Add links to queue.txt to give me some."
            if rest:
                msg += "\n\nProblems: " + "; ".join(rest)[:1500]
            log(msg)
            notify("Jarvis Shorts: nothing new", msg, priority=2)
            save_state(st)
            return 0
        log("Clip:", json.dumps(clip))
        src = download(clip, work)
    info = probe(src)
    log("Video:", info)
    words = [] if a.no_captions else transcribe(src)
    log(f"Heard {len(words)} words")
    pack = package(clip, words, info["dur"])
    if pack.get("skip") and not a.file:
        log("AI says this clip is gambling: skipping it")
        st["used"].append(clip["id"])
        save_state(st)
        return main_retry(a)
    pack["end"] = min(pack["end"], info["dur"])
    if pack["end"] - pack["start"] < 3:
        pack["start"], pack["end"] = 0, min(info["dur"], CFG["max_seconds"])
    name = clip.get("name") or clip.get("handle") or "Streamer"
    where = {"Twitch": "twitch.tv/", "Kick": "kick.com/", "YouTube": "youtube.com/"}.get(clip.get("platform"), "")
    credit = f"{name} on {clip['platform']}" if clip.get("platform") else name
    dest = work / "short.mp4"
    render(src, info, pack, words, credit, dest)
    log("Rendered", dest, f"{dest.stat().st_size / 1e6:.1f} MB")

    tags = list(dict.fromkeys(pack["hashtags"] + CFG.get("hashtags", [])))[:8]
    channel = f"https://{where}{clip['handle'].lstrip('@') if where != 'youtube.com/' else clip['handle']}" if where and clip.get("handle") else ""
    desc = "\n".join(x for x in [pack["description"], "", f"Credit: {name}" + (f" - {channel}" if channel else ""),
                                  CFG.get("credit_note", ""), "", " ".join(tags)] if x is not None).strip()
    meta = {"title": pack["title"], "description_full": desc, "url": clip.get("url", ""), "name": name}
    (OUT / "last.json").write_text(json.dumps({**meta, "hook": pack["hook"], "start": pack["start"], "end": pack["end"]}, indent=1))
    if a.no_publish:
        shutil.copy(dest, OUT / "short.mp4")
        log("Saved to", OUT / "short.mp4")
        log(json.dumps(meta, indent=1))
        return 0

    url, page = publish(dest, meta)
    uploaded = ""
    if CFG.get("auto_upload") and env("YT_REFRESH_TOKEN"):
        try:
            from youtube_upload import upload
            vid = upload(dest, pack["title"], desc, tags, CFG.get("upload_privacy", "private"))
            uploaded = f"Uploaded to YouTube ({CFG.get('upload_privacy', 'private')}): https://youtu.be/{vid}\n\n"
        except Exception as e:
            uploaded = f"Automatic upload failed ({e}). Post it by hand.\n\n"
    st["used"].append(clip["id"])
    st["made"] = st.get("made", 0) + 1
    if rest is not None:
        QUEUE_FILE.write_text("\n".join(rest) + "\n")
    save_state(st)
    how = "" if uploaded.startswith("Uploaded") else ("Tap 'Get video', then Share -> YouTube -> Short. "
                                                      "Long-press this message to copy the title and description.\n\n")
    notify(f"New Short: {name}", f"{uploaded}{how}TITLE:\n{pack['title']}\n\nDESCRIPTION:\n{desc}", url, page)
    log("Done:", url)
    return 0


_retries = 0


def main_retry(a):
    global _retries
    _retries += 1
    if _retries > 3:
        return 0
    return main()


if __name__ == "__main__":
    sys.exit(main())
