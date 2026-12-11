"""Jarvis Shorts maker (v2).

Each run picks the best moment it can find, in this order:
  1. links you put in queue.txt
  2. moments found in full stream replays by mine.py (already judged by the AI as postable)
  3. the most-watched new viewer clips (Twitch clips get extra seconds of context from the replay)
The AI rejects anything that doesn't make sense on its own. The winner is cut tight (dead air removed),
framed for a phone (follows the streamer's face, or facecam-on-top split for gaming), given a hook card,
bouncy word-by-word captions and emoji pops, then sent to your phone.

Local test:  python make_short.py --file clip.mp4 --name "Kai Cenat" --no-publish
"""
import argparse, datetime as dt, json, math, os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
CFG = json.loads((ROOT / "config.json").read_text())
STATE_FILE, QUEUE_FILE, MOMENTS_FILE = ROOT / "state.json", ROOT / "queue.txt", ROOT / "moments.json"
OUT, FONTS = ROOT / "out", ROOT / "fonts"
W, H = 1080, 1920
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
GOOD = CFG.get("min_score", 7)


def log(*a):
    print(*a, flush=True)


def env(k, d=""):
    return os.environ.get(k, d).strip()


def run(cmd, **kw):
    log("$", " ".join(str(c) for c in cmd)[:240])
    return subprocess.run(cmd, check=True, **kw)


# ================================================================ state files

def load_json(p, default):
    try:
        return json.loads(Path(p).read_text())
    except Exception:
        return default


def save_json(p, data):
    Path(p).write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")


def load_state():
    st = load_json(STATE_FILE, {})
    st.setdefault("used", []), st.setdefault("turn", 0), st.setdefault("made", 0), st.setdefault("mined", [])
    return st


def save_state(st):
    st["used"], st["mined"] = st["used"][-1000:], st["mined"][-300:]
    save_json(STATE_FILE, st)


# ================================================================ platforms

def since_iso(hours):
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


_tw = {}


def twitch_headers():
    cid, sec = env("TWITCH_CLIENT_ID"), env("TWITCH_CLIENT_SECRET")
    if not cid or not sec:
        raise RuntimeError("TWITCH_CLIENT_ID / TWITCH_CLIENT_SECRET not set")
    if "token" not in _tw:
        r = requests.post("https://id.twitch.tv/oauth2/token", timeout=20,
                          params={"client_id": cid, "client_secret": sec, "grant_type": "client_credentials"})
        r.raise_for_status()
        _tw["token"] = r.json()["access_token"]
    return {"Client-Id": cid, "Authorization": f"Bearer {_tw['token']}"}


def twitch_get(path, **params):
    r = requests.get("https://api.twitch.tv/helix/" + path, headers=twitch_headers(), params=params, timeout=20)
    r.raise_for_status()
    return r.json().get("data") or []


def twitch_user_id(handle):
    if handle not in _tw:
        u = twitch_get("users", login=handle)
        if not u:
            raise RuntimeError(f"no Twitch channel called {handle}")
        _tw[handle] = u[0]["id"]
    return _tw[handle]


def twitch_clips(handle, hours):
    skip = set(CFG.get("skip_twitch_game_ids", []))
    out = []
    for c in twitch_get("clips", broadcaster_id=twitch_user_id(handle), started_at=since_iso(hours), first=40):
        if str(c.get("game_id")) in skip:
            continue
        item = {"id": "tw:" + c["id"], "url": c["url"], "title": c["title"], "views": c["view_count"],
                "duration": c["duration"], "platform": "Twitch", "handle": handle, "kind": "clip"}
        if c.get("video_id") and c.get("vod_offset") is not None:  # we can grab the lead-up from the replay
            s = max(0, c["vod_offset"] - CFG.get("context_before", 35))
            item.update({"url": f"https://www.twitch.tv/videos/{c['video_id']}",
                         "section": (s, c["vod_offset"] + c["duration"] + 6), "clip_url": c["url"]})
        out.append(item)
    return out


def kick_get(url):
    try:
        from curl_cffi import requests as creq  # looks like a real browser, which Kick needs
        r = creq.get(url, impersonate="chrome", timeout=25)
    except ImportError:
        r = requests.get(url, headers={"User-Agent": UA, "Accept": "application/json"}, timeout=25)
    if r.status_code != 200:
        raise RuntimeError(f"Kick answered {r.status_code}")
    return r.json()


def kick_bad_category(cats):
    txt = " ".join(f"{c.get('name', '')} {c.get('slug', '')} {c.get('parent_category', '')} {' '.join(c.get('tags') or [])}"
                   for c in cats if c).lower()
    return any(k in txt for k in CFG.get("skip_categories", []))


def kick_clips(handle, hours):
    out = []
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)
    for span in ("day", "week"):
        for c in kick_get(f"https://kick.com/api/v2/channels/{handle}/clips?sort=view&time={span}").get("clips") or []:
            try:
                made = dt.datetime.fromisoformat(c["created_at"].replace("Z", "+00:00"))
            except Exception:
                made = dt.datetime.now(dt.timezone.utc)
            if made < cutoff or kick_bad_category([c.get("category")]):
                continue
            out.append({"id": "kick:" + c["id"], "url": f"https://kick.com/{handle}/clips/{c['id']}",
                        "stream": c.get("video_url") or c.get("clip_url"), "title": c.get("title") or "",
                        "views": c.get("view_count") or c.get("views") or 0, "duration": c.get("duration") or 0,
                        "platform": "Kick", "handle": handle, "kind": "clip"})
        if out:
            break
    return out


def banned(text):
    """Gambling clips get Shorts removed (YouTube bans promoting unapproved casinos), so skip them."""
    t = f" {(text or '').lower()} "
    return any(w in t for w in CFG.get("skip_words", []))


# ================================================================ candidates

def parse_time(s):
    n = 0.0
    for part in s.split(":"):
        n = n * 60 + float(part)
    return n


def from_queue():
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
                "handle": "", "name": name, "kind": "queue"}
        if m.group(2):
            clip["section"] = (parse_time(m.group(2)), parse_time(m.group(3)))
        return clip, lines[:i] + lines[i + 1:]
    return None, None


def from_moments(st):
    moments = load_json(MOMENTS_FILE, [])
    fresh = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=CFG.get("moment_max_age_days", 5))
    keep = [m for m in moments if m["id"] not in st["used"] and dt.datetime.fromisoformat(m["found"]) > fresh]
    save_json(MOMENTS_FILE, keep)
    if not keep:
        return None
    # best score first, but don't post the same streamer twice in a row if there's a choice
    last = st.get("last_name")
    keep.sort(key=lambda m: (m.get("name") == last, -m.get("score", 0)))
    return dict(keep[0], kind="moment")


def viewer_clips(st):
    streamers = CFG["streamers"]
    n, out = len(streamers), []
    for k in range(n):  # take turns so the channel stays varied
        s = streamers[(st.get("turn", 0) + k) % n]
        cands = []
        for src in s["sources"]:
            try:
                if src["platform"] == "twitch":
                    cands += twitch_clips(src["handle"], CFG["lookback_hours"])
                elif src["platform"] == "kick":
                    cands += kick_clips(src["handle"], CFG["lookback_hours"])
            except Exception as e:
                log(f"  skip {s['name']} ({src['platform']}): {e}")
        cands = [dict(c, name=s["name"]) for c in cands if c["id"] not in st["used"] and c["views"] >= CFG["min_views"]
                 and c["duration"] >= CFG["min_seconds"] - 2 and not banned(c.get("title"))]
        cands.sort(key=lambda c: -c["views"])
        out += cands[:2]
    return out


# ================================================================ download, audio, speech

def download(clip, work, section=None, quality=1080):
    """Downloads the clip (or just `section` seconds of a long video). Returns the file path."""
    dest = work / "src.mp4"
    for p in work.glob("src.*"):
        p.unlink()
    if clip.get("stream") and not section:
        try:
            run(["ffmpeg", "-y", "-loglevel", "error", "-user_agent", UA, "-i", clip["stream"], "-c", "copy", str(dest)])
            return dest
        except Exception as e:
            log("direct download failed, trying yt-dlp:", e)
    import yt_dlp
    opts = {"outtmpl": str(work / "src.%(ext)s"), "quiet": True, "no_warnings": True, "merge_output_format": "mp4",
            "format": f"bv*[height<={quality}]+ba/b[height<={quality}]/bv*+ba/b", "noplaylist": True,
            "concurrent_fragment_downloads": 8, "retries": 5}
    if section:
        opts["download_ranges"] = yt_dlp.utils.download_range_func([], [tuple(section)])
        opts["force_keyframes_at_cuts"] = True
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(clip["url"], download=True)
        clip["title"] = clip.get("title") or info.get("title") or ""
        clip["name"] = clip.get("name") or info.get("uploader") or info.get("channel") or ""
        clip["handle"] = clip.get("handle") or info.get("uploader_id") or ""
    files = sorted(work.glob("src.*"), key=lambda p: p.stat().st_size, reverse=True)
    if not files:
        raise RuntimeError("download produced no file")
    if files[0].suffix != ".mp4":
        run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(files[0]), "-c", "copy", str(dest)])
        return dest
    return files[0]


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,r_frame_rate:format=duration",
                        "-of", "json", str(path)], capture_output=True, text=True, check=True)
    d = json.loads(r.stdout)
    v = next((s for s in d["streams"] if s.get("codec_type") == "video"), None)
    if not v:
        raise RuntimeError("the clip has no video")
    return {"w": v["width"], "h": v["height"], "dur": float(d["format"].get("duration") or 0),
            "audio": any(s.get("codec_type") == "audio" for s in d["streams"])}


def load_audio(path, rate=16000):
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(rate),
                          "-f", "f32le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def loudness(audio, rate=16000, step=0.5):
    """dB level every `step` seconds."""
    import numpy as np
    n = int(rate * step)
    k = len(audio) // n
    if k == 0:
        return np.zeros(0)
    blocks = audio[:k * n].reshape(k, n)
    return 20 * np.log10(np.sqrt((blocks ** 2).mean(axis=1)) + 1e-6)


_models = {}


def whisper(name):
    from faster_whisper import WhisperModel
    if name not in _models:
        _models[name] = WhisperModel(name, device="cpu", compute_type="int8")
    return _models[name]


def transcribe_audio(audio, model=None):
    """Word-by-word timings. Returns [] if speech recognition fails."""
    try:
        segs, _ = whisper(model or CFG.get("whisper_model", "small.en")).transcribe(
            audio, word_timestamps=True, vad_filter=True, beam_size=1 if model else 3, condition_on_previous_text=False)
        words = []
        for s in segs:
            for w in s.words or []:
                t = w.word.strip()
                if t:
                    words.append({"t": t, "s": round(float(w.start), 2), "e": round(float(w.end), 2)})
        return words
    except Exception as e:
        log("speech recognition failed:", e)
        return []


# ================================================================ AI

def groq_json(prompt, effort="medium"):
    key = env("GROQ_API_KEY")
    if not key:
        return None
    body = {"model": env("GROQ_MODEL") or CFG.get("ai_model", "openai/gpt-oss-120b"),
            "messages": [{"role": "user", "content": prompt}], "response_format": {"type": "json_object"},
            "temperature": 0.6, "reasoning_effort": effort}
    for attempt in range(8):
        try:
            r = requests.post("https://api.groq.com/openai/v1/chat/completions", timeout=120,
                              headers={"Authorization": f"Bearer {key}"}, json=body)
            if r.status_code == 429:
                wait = float(r.headers.get("retry-after") or 20)
                log(f"  AI busy, waiting {wait:.0f}s")
                time.sleep(min(wait, 90) + 1)
                continue
            if r.status_code == 400 and "reasoning_effort" in r.text:
                body.pop("reasoning_effort", None)
                continue
            r.raise_for_status()
            return json.loads(r.json()["choices"][0]["message"]["content"])
        except Exception as e:
            log("  AI error:", e)
            time.sleep(5)
    return None


def transcript_lines(words, offset=0.0, per=9):
    lines = []
    for i in range(0, len(words), per):
        chunk = words[i:i + per]
        lines.append(f"[{chunk[0]['s'] - offset:.1f}] " + " ".join(w["t"] for w in chunk))
    return "\n".join(lines)


def judge(name, platform, words, dur, title="", spikes=(), effort="medium", offset=0.0):
    """Asks the AI whether this footage holds a postable moment, and how to package it.
    Times in and out are seconds from `offset` (the start of the footage being judged)."""
    lo, hi = CFG["min_seconds"], CFG["max_seconds"]
    others = ", ".join(s["name"] for s in CFG["streamers"])
    prompt = f"""You are the editor of a viral YouTube Shorts channel that posts the best livestream moments of {others}.

Footage: {dur:.0f} seconds of {name}'s stream on {platform}.
{('Viewer clip title: ' + title) if title else ''}
{('Loud moments (screaming/laughing/hype) at seconds: ' + ', '.join(f'{s:.0f}' for s in spikes)) if spikes else ''}
Transcript (each line starts with [seconds]):
{transcript_lines(words, offset) or '(no speech detected)'}

Decide if this contains a moment that works as a Short for someone who has never seen {name}.
A great Short: makes sense on its own within 3 seconds; has a clear setup and a payoff (a funny line, a shocking
reaction, a fail, a roast, an argument, a hype or wholesome moment); the payoff lands before the end; no dead air.

Return JSON:
"score": 1-10. 9-10 = could go viral, 7-8 = solid, under 7 = don't post. Be strict: random chatter, inside jokes,
  moments that need context, or nothing happening = 1-4. Gambling/casino = 1.
"why": one short sentence.
"start", "end": the best cut, {lo}-{hi} seconds long, in the same seconds as the transcript. Start 1-2 seconds before
  the setup begins (never mid-sentence). End about 1.5 seconds after the payoff reaction.
"hook": on-screen text for the first 3 seconds, max 6 words. It must tease the payoff that really happens, so viewers
  stay to see it (curiosity, not lies). Examples of the style: "SHE DIDN'T EXPECT THIS ANSWER", "HE GOT CAUGHT LACKING",
  "WAIT FOR CHAT'S REACTION".
"title": YouTube title, max 60 characters, includes "{name}", true to the clip, makes people curious; may end with one emoji.
"description": one line saying what happens.
"hashtags": 3-5 hashtags.
"emphasis": up to 6 words from the transcript that should pop in the captions (the punchline and key words).
"emojis": up to 3 objects {{"t": seconds, "e": "one emoji"}} at the funniest or most shocking reactions.

Rules: never invent events or quotes; never claim crimes, deaths, injuries, arrests, cheating or scandals that aren't
plainly shown; no slurs; no sexual remarks about real people."""
    p = groq_json(prompt, effort)
    if not p:
        return None
    try:
        s, e = float(p.get("start", 0)), float(p.get("end", dur))
    except Exception:
        s, e = 0.0, dur
    s = max(0.0, min(s, dur - lo))
    e = min(dur, max(e, s + lo), s + hi)
    tags = [h if str(h).startswith("#") else "#" + str(h) for h in (p.get("hashtags") or []) if h][:5]
    emo = []
    for x in p.get("emojis") or []:
        try:
            emo.append({"t": float(x["t"]), "e": str(x["e"])[:8]})
        except Exception:
            pass
    return {"score": float(p.get("score") or 0), "why": str(p.get("why") or ""), "start": s, "end": e,
            "hook": str(p.get("hook") or "").strip(), "title": str(p.get("title") or "").strip()[:95],
            "description": str(p.get("description") or "").strip(), "hashtags": tags,
            "emphasis": [str(w).lower().strip(".,!?\"'") for w in (p.get("emphasis") or [])][:8], "emojis": emo[:3]}


# ================================================================ editing: tighten (remove dead air)

def tighten(src, start, end, words, work):
    """Cuts [start, end] and removes silent gaps with no speech. Returns (file, timeline map)."""
    audio = load_audio(src)
    lv = loudness(audio, step=0.1)
    import numpy as np
    quiet = float(np.median(lv)) - 4 if len(lv) else -60
    inside = [w for w in words if w["s"] >= start - 0.1 and w["e"] <= end + 0.3]
    cuts = []
    gap_min, pad = CFG.get("cut_gaps_over", 0.65), 0.12
    prev_end = start
    for w in inside + [{"s": end, "e": end}]:
        a, b = prev_end + pad, w["s"] - pad
        if b - a > gap_min - 2 * pad:
            seg = lv[int(a * 10):int(b * 10)]
            if len(seg) and float(seg.max()) < quiet + 8:  # silence (no screaming or action noise)
                cuts.append((a, b))
        prev_end = max(prev_end, w["e"])
    keep, t = [], start
    for a, b in cuts:
        if a > t:
            keep.append((t, a))
        t = b
    if end > t:
        keep.append((t, end))
    keep = [(a, b) for a, b in keep if b - a > 0.08] or [(start, end)]
    removed = (end - start) - sum(b - a for a, b in keep)
    log(f"Tighten: {len(keep)} pieces, removed {removed:.1f}s of dead air")
    info = probe(src)
    parts, fc = [], []
    for i, (a, b) in enumerate(keep):
        fc.append(f"[0:v]trim={a:.3f}:{b:.3f},setpts=PTS-STARTPTS,fps=30[v{i}]")
        if info["audio"]:
            fc.append(f"[0:a]atrim={a:.3f}:{b:.3f},asetpts=PTS-STARTPTS[a{i}]")
        parts.append(f"[v{i}]" + (f"[a{i}]" if info["audio"] else ""))
    fc.append("".join(parts) + f"concat=n={len(keep)}:v=1:a={1 if info['audio'] else 0}[v]" + ("[a]" if info["audio"] else ""))
    out = work / "tight.mp4"
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-filter_complex", ";".join(fc), "-map", "[v]"]
    cmd += ["-map", "[a]", "-c:a", "aac", "-b:a", "192k"] if info["audio"] else []
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "16", str(out)]
    run(cmd)
    tl, acc = [], 0.0
    for a, b in keep:
        tl.append((a, b, acc))
        acc += b - a
    return out, tl


def remap(t, tl):
    for a, b, n in tl:
        if t < a:
            return n
        if t <= b:
            return n + t - a
    return tl[-1][2] + tl[-1][1] - tl[-1][0] if tl else t


# ================================================================ framing: follow the face / facecam split

def face_model():
    """YuNet face detector (OpenCV, MIT licence), downloaded once."""
    p = ROOT / "models" / "face_detection_yunet_2023mar.onnx"
    if not p.exists() or p.stat().st_size < 100000:
        p.parent.mkdir(exist_ok=True)
        for u in ("https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
                  "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"):
            try:
                r = requests.get(u, timeout=60)
                if r.ok and len(r.content) > 100000:
                    p.write_bytes(r.content)
                    break
            except Exception:
                pass
    if not p.exists() or p.stat().st_size < 100000:
        raise RuntimeError("couldn't download the face model")
    return p


def analyze_faces(path, info):
    """Looks at ~3 frames a second and decides the layout: 'track' (follow a face), 'facecam' (gaming with webcam)
    or 'blur' (fit the whole picture over a blurred copy)."""
    try:
        import cv2
        model = face_model()
    except Exception as e:
        log("face detection unavailable:", e)
        return {"mode": "blur"}
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    step = max(1, int(round(fps / 3)))
    iw, ih = info["w"], info["h"]
    sc = 640 / iw
    sh = int(ih * sc)
    det = cv2.FaceDetectorYN.create(str(model), "", (640, sh), 0.72, 0.3, 20)
    samples, i = [], 0
    while True:
        ok = cap.grab()
        if not ok:
            break
        if i % step == 0:
            ok, frame = cap.retrieve()
            if not ok:
                break
            small = cv2.resize(frame, (640, sh))
            _, faces = det.detect(small)
            faces = [] if faces is None else [f[:4] for f in faces if f[2] >= 12]
            samples.append((i / fps, [(float(x) / sc, float(y) / sc, float(w) / sc, float(h) / sc) for (x, y, w, h) in faces]))
        i += 1
    cap.release()
    if not samples:
        return {"mode": "blur"}
    with_faces = [s for s in samples if s[1]]
    frac = len(with_faces) / len(samples)
    if not with_faces:
        return {"mode": "blur"}
    import numpy as np
    biggest = [max(f, key=lambda b: b[2]) for _, f in with_faces]
    med_w = float(np.median([b[2] for b in biggest])) / iw
    cx = np.array([b[0] + b[2] / 2 for b in biggest]) / iw
    cy = np.array([b[1] + b[3] / 2 for b in biggest]) / ih
    log(f"Faces in {frac:.0%} of frames, typical face width {med_w:.1%} of the picture")
    if frac >= 0.3 and med_w >= 0.06 and iw > ih:
        # follow the main face with a 9:16 window, moving smoothly, only when the face drifts off-centre
        cw = int(ih * 9 / 16) // 2 * 2
        cam, pts = None, []
        for t, faces in samples:
            if faces:
                if cam is None:
                    target = max(faces, key=lambda b: b[2])
                else:  # prefer the face near where we are already looking unless another is much bigger
                    big = max(b[2] for b in faces)
                    near = [b for b in faces if b[2] >= 0.6 * big]
                    target = min(near, key=lambda b: abs(b[0] + b[2] / 2 - cam))
                tx = target[0] + target[2] / 2
                if cam is None:
                    cam = tx
                elif abs(tx - cam) > cw * 0.16:
                    cam += (tx - cam) * 0.35
            pts.append((t, cam))
        first = next((c for _, c in pts if c is not None), iw / 2)
        path_x = []
        for t, c in pts:
            c = first if c is None else c
            path_x.append((t, int(min(max(c - cw / 2, 0), iw - cw))))
        return {"mode": "track", "cw": cw, "path": path_x}
    if frac >= 0.45 and med_w < 0.06 and np.std(cx) < 0.05 and np.std(cy) < 0.05:
        bw = float(np.median([b[2] for b in biggest]))
        fx, fy = float(np.median(cx)) * iw, float(np.median(cy)) * ih
        rh = min(ih, bw * 3.4)
        rw = min(iw, rh * W / 640)
        x = int(min(max(fx - rw / 2, 0), iw - rw)) // 2 * 2
        y = int(min(max(fy - rh * 0.45, 0), ih - rh)) // 2 * 2
        return {"mode": "facecam", "cam": (x, y, int(rw) // 2 * 2, int(rh) // 2 * 2)}
    return {"mode": "blur"}


# ================================================================ captions & hook (ASS subtitles)

SLURS = re.compile(r"\b(nigg\w*|n[i1]gg\w*|fagg?\w*|retard\w*)\b", re.I)
SWEARS = re.compile(r"\b(fuck\w*|shit\w*|bitch\w*|motherfuck\w*|dick\w*|pussy|cunt\w*)\b", re.I)


def clean_word(t):
    t = t.strip().replace("\\", "/").replace("{", "(").replace("}", ")")
    t = re.sub(r"^[^\w'$#]+|[^\w'!?$%]+$", "", t)
    if SLURS.search(t):
        return "****"
    if CFG.get("censor_captions", True) and SWEARS.search(t):
        t = t[0] + "*" * (len(t) - 2) + t[-1] if len(t) > 2 else "**"
    return t.upper()


def ass_text(s):
    s = "".join(ch for ch in s if ord(ch) < 0x2000 or 0x2010 <= ord(ch) <= 0x206F)  # emoji are drawn separately
    return s.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", " ").strip()


def ts(t):
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def col(hexrgb):
    r, g, b = hexrgb[0:2], hexrgb[2:4], hexrgb[4:6]
    return f"&H{b}{g}{r}&"


def make_ass(path, layout, hook, words, length, emphasis, credit, title_line):
    cap_font = "Luckiest Guy" if (FONTS / "LuckiestGuy-Regular.ttf").exists() else "DejaVu Sans"
    hook_font = "Anton" if (FONTS / "Anton-Regular.ttf").exists() else "DejaVu Sans"
    mode = layout["mode"]
    cap_y = {"track": 1290, "facecam": 650, "blur": layout.get("bottom", 1330) + 110}[mode]
    hook_y = {"track": 520, "facecam": 1050, "blur": max(200, layout.get("top", 515) - 150)}[mode]
    hi, emph = col(CFG.get("caption_highlight", "FFE600")), col(CFG.get("caption_emphasis", "39FF14"))
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{cap_font},{CFG.get('caption_size', 92)},&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,0,0,0,0,100,100,2,0,1,9,5,5,50,50,0,1
Style: Hook,{hook_font},{100 if hook_font == 'Anton' else 70},&H00000000,&H00000000,&H00FFFFFF,&H64000000,0,0,0,0,100,100,1,0,3,22,0,5,90,90,0,1
Style: Top,{hook_font},{70 if hook_font == 'Anton' else 56},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,1,0,1,6,3,8,70,70,0,1
Style: Credit,DejaVu Sans,32,&H00F0F0F0,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,3,1,2,40,40,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    hook_t = ass_text(hook).upper()
    if hook_t:  # big white card with black text for the first ~3s, popping in
        hold = min(3.2, length)
        ev.append(f"Dialogue: 5,{ts(0)},{ts(hold)},Hook,,0,0,0,,{{\\pos(540,{hook_y})\\fscx70\\fscy70"
                  f"\\t(0,140,\\fscx108\\fscy108)\\t(140,240,\\fscx100\\fscy100)\\fad(0,180)}}{hook_t}")
        if mode == "blur" and title_line:  # black-bar layout: keep the hook as a header after the card
            ev.append(f"Dialogue: 4,{ts(hold)},{ts(length)},Top,,0,0,0,,{{\\pos(540,{max(140, layout.get('top', 515) - 260)})\\fad(200,0)}}{hook_t}")
    if credit:
        y = {"track": 1880, "facecam": 1880, "blur": layout.get("bottom", 1330) + 44}[mode]
        ev.append(f"Dialogue: 1,{ts(0)},{ts(length)},Credit,,0,0,0,,{{\\pos(540,{y})}}{ass_text(credit)}")
    # captions: 1-3 words at a time; the word being said turns yellow and bounces; key words go green and bigger
    chunks, cur = [], []
    for w in words:
        if cur and (len(cur) >= 3 or w["s"] - cur[-1]["e"] > 0.45 or w["e"] - cur[0]["s"] > 1.2
                    or re.search(r"[.!?]$", cur[-1]["t"])):
            chunks.append(cur)
            cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)
    for ci, ch in enumerate(chunks):
        nxt = chunks[ci + 1][0]["s"] if ci + 1 < len(chunks) else length
        chunk_end = min(nxt, ch[-1]["e"] + 0.5, length)
        for wi, w in enumerate(ch):
            s = w["s"]
            e = ch[wi + 1]["s"] if wi + 1 < len(ch) else chunk_end
            if e <= s:
                continue
            parts = []
            for k, x in enumerate(ch):
                t = clean_word(x["t"])
                if not t:
                    continue
                key = re.sub(r"[^\w']", "", x["t"].lower())
                if k == wi:
                    big = 122 if key in emphasis else 112
                    parts.append(f"{{\\c{hi}\\fscx{big}\\fscy{big}\\t(0,110,\\fscx{big - 8}\\fscy{big - 8})}}{t}{{\\c&HFFFFFF&\\fscx100\\fscy100}}")
                elif key in emphasis:
                    parts.append(f"{{\\c{emph}}}{t}{{\\c&HFFFFFF&}}")
                else:
                    parts.append(t)
            if not parts:
                continue
            pop = "\\fscx80\\fscy80\\t(0,90,\\fscx100\\fscy100)" if wi == 0 else ""
            ev.append(f"Dialogue: 3,{ts(s)},{ts(e)},Cap,,0,0,0,,{{\\pos(540,{cap_y}){pop}}}{' '.join(parts)}")
    Path(path).write_text(head + "\n".join(ev) + "\n", encoding="utf-8")
    return cap_y


# ================================================================ emoji pops

def emoji_png(e, work):
    cps = "-".join(f"{ord(c):x}" for c in e if ord(c) != 0xFE0F)
    if not cps:
        return None
    out = work / f"emoji-{cps}.png"
    if out.exists():
        return out
    base = "https://cdn.jsdelivr.net/gh/jdecked/twemoji@latest/assets"
    try:
        if shutil.which("rsvg-convert"):
            svg = requests.get(f"{base}/svg/{cps}.svg", timeout=15)
            if svg.ok:
                (work / "e.svg").write_bytes(svg.content)
                run(["rsvg-convert", "-w", "220", "-h", "220", "-o", str(out), str(work / "e.svg")])
                return out
        png = requests.get(f"{base}/72x72/{cps}.png", timeout=15)
        if png.ok:
            out.write_bytes(png.content)
            return out
    except Exception as ex:
        log("emoji skipped:", ex)
    return None


# ================================================================ final render

def render(src, info, pack, words, credit, dest, work):
    tight, tl = tighten(src, pack["start"], pack["end"], words, work)
    tinfo = probe(tight)
    length = tinfo["dur"]
    words = [{"t": w["t"], "s": remap(w["s"], tl), "e": remap(w["e"], tl)} for w in words
             if w["s"] >= pack["start"] - 0.05 and w["e"] <= pack["end"] + 0.3]
    layout = analyze_faces(tight, tinfo)
    log("Layout:", layout["mode"])
    iw, ih = tinfo["w"], tinfo["h"]
    if layout["mode"] == "track":
        cw = layout["cw"]
        cmds = work / "cmds.txt"
        cmds.write_text("".join(f"{t:.2f} crop@c x {x};\n" for t, x in layout["path"]))
        filt = (f"[0:v]sendcmd=f={cmds.name},crop@c=w={cw}:h=ih:x={layout['path'][0][1]}:y=0,"
                f"scale={W}:{H}:flags=lanczos,setsar=1[base]")
    elif layout["mode"] == "facecam":
        x, y, cwid, chei = layout["cam"]
        gw = min(iw, int(ih * W / 1280)) // 2 * 2
        filt = (f"[0:v]split[a][b];[a]crop={cwid}:{chei}:{x}:{y},scale={W}:640,setsar=1[top];"
                f"[b]crop={gw}:ih:(iw-{gw})/2:0,scale={W}:1280,setsar=1[bot];[top][bot]vstack[base]")
    elif ih > iw * 1.2:  # already vertical
        filt = f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1[base]"
        layout = {"mode": "track"}
    else:
        cw = min(iw, int(ih * 4 / 3)) // 2 * 2
        fg_h = int(round(W * ih / cw / 2)) * 2
        y = (H - fg_h) // 2 - 40
        layout.update({"top": y, "bottom": y + fg_h})
        filt = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=24:2,eq=brightness=-0.2[bg];"
                f"[0:v]crop={cw}:ih,scale={W}:{fg_h},setsar=1[fg];[bg][fg]overlay=0:{y}[base]")
    ass = work / "subs.ass"
    cap_y = make_ass(ass, layout, pack["hook"], words, length, set(pack.get("emphasis") or []), credit, True)
    fontsdir = str(FONTS) if FONTS.exists() else "/usr/share/fonts"
    filt += f";[base]ass={ass.name}:fontsdir={fontsdir}[subs]"
    inputs, last, n_in = ["-i", str(tight)], "[subs]", 1
    for k, em in enumerate(pack.get("emojis") or []):
        png = emoji_png(em["e"], work)
        t = remap(em["t"], tl) if em["t"] >= pack["start"] else None
        if not png or t is None or t > length - 0.5:
            continue
        idx = n_in
        n_in += 1
        inputs += ["-loop", "1", "-t", "1.4", "-i", str(png)]
        side = 760 if k % 2 == 0 else 140
        ey = cap_y - 250
        filt += (f";[{idx}:v]scale=180:180,format=rgba,fade=in:st=0:d=0.12:alpha=1,fade=out:st=1.15:d=0.25:alpha=1,"
                 f"setpts=PTS-STARTPTS+{t:.2f}/TB[e{k}];{last}[e{k}]overlay={side}:{ey}:eof_action=pass[o{k}]")
        last = f"[o{k}]"
    filt += f";{last}fps=30,format=yuv420p[v]"
    # mute slurs in the audio as well as hiding them in the captions
    mutes = [(w["s"], w["e"]) for w in words if SLURS.search(w["t"])]
    af = "".join(f"volume=enable='between(t,{a:.2f},{b:.2f})':volume=0," for a, b in mutes)
    af += "loudnorm=I=-14:TP=-1.5:LRA=11"
    cmd = ["ffmpeg", "-y", "-loglevel", "error"] + inputs
    if tinfo["audio"]:
        filt += f";[0:a]{af}[a]"
    else:
        cmd += ["-f", "lavfi", "-t", f"{length:.2f}", "-i", "anullsrc=r=48000:cl=stereo"]
    cmd += ["-filter_complex", filt, "-map", "[v]", "-map", "[a]" if tinfo["audio"] else f"{n_in}:a",
            "-c:v", "libx264", "-preset", "medium", "-crf", "21", "-maxrate", "8M", "-bufsize", "12M",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", "-t", f"{length:.2f}", str(dest)]
    run(cmd, cwd=str(work))
    return layout["mode"], length


# ================================================================ publishing

def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "short"


def publish(video, meta):
    repo = env("GITHUB_REPOSITORY")
    stamp = dt.datetime.now(dt.timezone.utc)
    tag = f"short-{stamp:%Y%m%d-%H%M}-{slug(meta['name'])}"
    name = f"{slug(meta['name'])}-{stamp:%m%d%H%M}.mp4"
    final = video.with_name(name)
    shutil.copy(video, final)
    notes = (f"**Title:** {meta['title']}\n\n**Description:**\n\n{meta['description_full']}\n\n"
             f"Score: {meta.get('score', '?')}/10 - {meta.get('why', '')}\n\nSource: {meta['url']}")
    run(["gh", "release", "create", tag, str(final), "--title", meta["title"][:100], "--notes", notes])
    try:  # keep only the newest 40 Shorts
        r = subprocess.run(["gh", "release", "list", "--limit", "200", "--json", "tagName,createdAt"],
                           capture_output=True, text=True, check=True)
        rel = sorted([x for x in json.loads(r.stdout) if x["tagName"].startswith("short-")], key=lambda x: x["createdAt"])
        for x in rel[:-40]:
            subprocess.run(["gh", "release", "delete", x["tagName"], "--yes", "--cleanup-tag"], check=False)
    except Exception as e:
        log("cleanup skipped:", e)
    return f"https://github.com/{repo}/releases/download/{tag}/{name}", f"https://github.com/{repo}/releases/tag/{tag}"


def quiet_now():
    try:
        a, b = [int(x) for x in CFG.get("quiet_hours", "").split("-")]
    except Exception:
        return False
    h = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=CFG.get("utc_offset_hours", 0))).hour
    return (a <= h or h < b) if a > b else (a <= h < b)


def notify(title, message, url=None, page=None, priority=4, call=False):
    topic = env("NTFY_TOPIC")
    if not topic:
        log("NTFY_TOPIC not set: no phone notification")
        return
    body = {"topic": topic, "title": title, "message": message[:3800], "priority": priority, "tags": ["movie_camera"]}
    if url:
        body.update({"attach": url, "click": page or url,
                     "actions": [{"action": "view", "label": "Get video", "url": url},
                                 {"action": "view", "label": "Open YouTube", "url": "https://studio.youtube.com"}]})
    app = CFG.get("jarvis_app_url", "").strip()
    if call and app and not quiet_now():  # ring like a phone call; tapping it opens Jarvis on the call screen
        link = app.split("?")[0] + "?call=short"
        body.update({"priority": 5, "tags": ["telephone_receiver"], "title": "Jarvis is calling: " + title,
                     "click": link})
        body["actions"] = [{"action": "view", "label": "Answer", "url": link}] + body.get("actions", [])[:2]
    try:
        requests.post(env("NTFY_SERVER") or "https://ntfy.sh", json=body, timeout=20).raise_for_status()
    except Exception as e:
        log("ntfy failed:", e)


# ================================================================ main

def prepare(clip, work, st):
    """Downloads and judges one candidate. Returns (src, info, words, pack) or None if it isn't good enough."""
    lo, hi = CFG["min_seconds"], CFG["max_seconds"]
    if clip["kind"] == "moment":
        pad0 = min(2.0, clip["start"])
        src = download(clip, work, (clip["start"] - pad0, clip["end"] + 1.5))
        info = probe(src)
        words = transcribe_audio(load_audio(src))
        shift = clip["start"] - pad0
        pack = {k: clip.get(k) for k in ("hook", "title", "description", "hashtags", "emphasis", "score", "why")}
        pack.update({"start": pad0, "end": min(info["dur"], pad0 + clip["end"] - clip["start"]),
                     "emojis": [{"t": e["t"] - shift, "e": e["e"]} for e in clip.get("emojis") or []]})
        return src, info, words, pack
    try:
        src = download(clip, work, clip.get("section"))
    except Exception as e:
        if clip.get("clip_url"):  # replay not available: fall back to the clip itself
            log("replay download failed, using the clip:", e)
            clip = dict(clip, url=clip["clip_url"], section=None)
            src = download(clip, work)
        else:
            raise
    info = probe(src)
    if info["dur"] < lo - 1:
        log("too short")
        return None
    words = transcribe_audio(load_audio(src))
    log(f"Heard {len(words)} words")
    lv = loudness(load_audio(src), step=0.5)
    import numpy as np
    spikes = [i * 0.5 for i in range(len(lv)) if len(lv) and lv[i] > float(np.median(lv)) + 10][:12]
    pack = judge(clip.get("name") or "the streamer", clip.get("platform") or "stream", words, info["dur"],
                 clip.get("title", ""), spikes)
    if pack is None:
        log("No AI available: using the whole clip")
        pack = {"score": 7, "why": "", "start": 0, "end": min(info["dur"], hi), "hook": "", "emphasis": [], "emojis": [],
                "title": f"{clip.get('name', '')} {clip.get('title', '')}".strip()[:90], "description": "", "hashtags": []}
    log(f"AI score {pack['score']}/10: {pack['why']}")
    if clip["kind"] != "queue" and pack["score"] < GOOD:
        return None
    return src, info, words, pack


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", help="make a Short from this local video instead of finding one")
    ap.add_argument("--name", default="", help="streamer name, with --file")
    ap.add_argument("--no-publish", action="store_true")
    a = ap.parse_args()

    st = load_state()
    OUT.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="short-"))
    queue_rest = None
    tried = []
    result = None
    if a.file:
        shutil.copy(a.file, work / "in.mp4")
        clip = {"id": "file:" + a.file, "url": a.file, "title": Path(a.file).stem, "name": a.name or "Streamer",
                "platform": "", "handle": "", "kind": "queue"}
        info = probe(work / "in.mp4")
        words = transcribe_audio(load_audio(work / "in.mp4"))
        pack = judge(clip["name"], "stream", words, info["dur"], clip["title"]) or {
            "score": 0, "why": "", "start": 0, "end": min(info["dur"], CFG["max_seconds"]), "hook": "WAIT FOR IT",
            "emphasis": [], "emojis": [], "title": clip["title"], "description": "", "hashtags": []}
        result = (clip, work / "in.mp4", info, words, pack)
    else:
        cands = []
        q, queue_rest = from_queue()
        if q:
            cands.append(q)
        m = from_moments(st)
        if m:
            cands.append(m)
        if len(cands) < 4:
            cands += viewer_clips(st)
        for clip in cands[:CFG.get("max_attempts", 5)]:
            log(f"\n=== Trying {clip.get('name', '?')} ({clip['kind']}): {clip['url']}")
            tried.append(clip)
            try:
                got = prepare(clip, work, st)
            except Exception as e:
                log("  failed:", e)
                got = None
            if clip["kind"] != "queue":
                st["used"].append(clip["id"])
            if got:
                result = (clip, *got)
                break
            log("  not good enough, trying the next one")
        if clip_is_queue(tried) and queue_rest is not None:
            QUEUE_FILE.write_text("\n".join(queue_rest) + "\n")
    if not result:
        save_state(st)
        msg = ("I checked " + str(len(tried)) + " moments but none were good enough to post. "
               "I'll look again next time. You can also add links to queue.txt.")
        log(msg)
        notify("Jarvis Shorts: skipped this round", msg, priority=2)
        return 0

    clip, src, info, words, pack = result
    name = clip.get("name") or clip.get("handle") or "Streamer"
    credit = f"{name} on {clip['platform']}" if clip.get("platform") else name
    dest = work / "short.mp4"
    layout, length = render(src, info, pack, words, credit, dest, work)
    log(f"Rendered {length:.1f}s, {layout} layout, {dest.stat().st_size / 1e6:.1f} MB")

    tags = list(dict.fromkeys((pack.get("hashtags") or []) + CFG.get("hashtags", [])))[:8]
    where = {"Twitch": "twitch.tv/", "Kick": "kick.com/", "YouTube": "youtube.com/"}.get(clip.get("platform"), "")
    channel = f"https://{where}{clip['handle']}" if where and clip.get("handle") else ""
    desc = "\n".join([pack.get("description") or "", "", f"Credit: {name}" + (f" - {channel}" if channel else ""),
                      CFG.get("credit_note", ""), "", " ".join(tags)]).strip()
    title = pack.get("title") or f"{name} moment"
    meta = {"title": title, "description_full": desc, "url": clip.get("url", ""), "name": name,
            "score": pack.get("score"), "why": pack.get("why")}
    save_json(OUT / "last.json", {**meta, "hook": pack.get("hook"), "layout": layout, "length": length})
    if a.no_publish:
        shutil.copy(dest, OUT / "short.mp4")
        log("Saved to", OUT / "short.mp4")
        log(json.dumps(meta, indent=1, ensure_ascii=False))
        return 0

    url, page = publish(dest, meta)
    uploaded = ""
    if CFG.get("auto_upload") and env("YT_REFRESH_TOKEN"):
        try:
            from youtube_upload import upload
            vid = upload(dest, title, desc, tags, CFG.get("upload_privacy", "private"))
            uploaded = f"Uploaded to YouTube ({CFG.get('upload_privacy', 'private')}): https://youtu.be/{vid}\n\n"
        except Exception as e:
            uploaded = f"Automatic upload failed ({e}). Post it by hand.\n\n"
    st["made"] = st.get("made", 0) + 1
    st["last_name"] = name
    st["turn"] = (st.get("turn", 0) + 1) % len(CFG["streamers"])
    st.setdefault("history", []).append({"when": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"),
                                         "name": name, "title": title, "score": pack.get("score"), "video": url})
    st["history"] = st["history"][-30:]
    save_state(st)
    how = "" if uploaded.startswith("Uploaded") else ("Tap 'Get video', then Share -> YouTube -> Short. "
                                                      "Long-press this message to copy the title and description.\n\n")
    notify(f"New Short ({pack.get('score', '?'):.0f}/10): {name}" if isinstance(pack.get("score"), (int, float)) else f"New Short: {name}",
           f"{uploaded}{how}TITLE:\n{title}\n\nDESCRIPTION:\n{desc}", url, page, call=CFG.get("call_when_done", True))
    log("Done:", url)
    return 0


def clip_is_queue(tried):
    return any(c["kind"] == "queue" for c in tried)


if __name__ == "__main__":
    sys.exit(main())
