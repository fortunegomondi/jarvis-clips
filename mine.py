"""Jarvis replay miner: finds the best moments in your streamers' full stream replays (VODs).

Runs once or twice a day (see .github/workflows/mine.yml). For each new replay it:
  1. downloads only the sound (small and fast),
  2. finds the loudest, most hyped stretches (screaming, laughing, chat-worthy moments) and, on Twitch, the spots
     viewers clipped,
  3. listens to ~1.5 minutes around each one and asks the AI: does this make sense as a Short with a setup and payoff?
  4. saves the good ones (score 7+) to moments.json, with the cut, hook, title and captions ready.
make_short.py then posts the best saved moments first.
"""
import datetime as dt, json, re, sys, tempfile, time
from pathlib import Path

import make_short as M
from make_short import CFG, log

PRE, POST = 62, 28  # seconds of footage to judge before / after each loud peak


# ---------------------------------------------------------------- find replays

def parse_twitch_duration(s):
    n = 0
    for v, u in re.findall(r"(\d+)([hms])", s or ""):
        n += int(v) * {"h": 3600, "m": 60, "s": 1}[u]
    return n


def twitch_vods(handle, max_age):
    uid = M.twitch_user_id(handle)
    out = []
    for v in M.twitch_get("videos", user_id=uid, type="archive", first=5):
        made = dt.datetime.fromisoformat(v["created_at"].replace("Z", "+00:00"))
        if (dt.datetime.now(dt.timezone.utc) - made).days > max_age or M.banned(v.get("title")):
            continue
        # spots viewers clipped in this replay are strong hints
        hints = []
        try:
            for c in M.twitch_get("clips", broadcaster_id=uid, started_at=made.strftime("%Y-%m-%dT%H:%M:%SZ"), first=50):
                if c.get("video_id") == v["id"] and c.get("vod_offset") is not None:
                    hints.append((c["vod_offset"] + c["duration"] * 0.75, c["view_count"], c.get("title", "")))
        except Exception as e:
            log("  clip hints skipped:", e)
        out.append({"id": "twvod:" + v["id"], "url": v["url"], "title": v.get("title", ""), "platform": "Twitch",
                    "handle": handle, "duration": parse_twitch_duration(v.get("duration")), "hints": hints})
    return out


def kick_vods(handle, max_age):
    out = []
    for v in M.kick_get(f"https://kick.com/api/v2/channels/{handle}/videos")[:8]:
        try:
            made = dt.datetime.fromisoformat(v["start_time"].replace(" ", "T") + "+00:00")
        except Exception:
            continue
        if (dt.datetime.now(dt.timezone.utc) - made).days > max_age or v.get("is_live"):
            continue
        if M.kick_bad_category(v.get("categories") or []) or M.banned(v.get("session_title")):
            continue
        uuid = (v.get("video") or {}).get("uuid")
        if uuid:
            out.append({"id": "kickvod:" + uuid, "url": f"https://kick.com/{handle}/videos/{uuid}",
                        "title": v.get("session_title", ""), "platform": "Kick", "handle": handle,
                        "duration": (v.get("duration") or 0) / 1000, "hints": []})
    return out


def youtube_vods(handle, max_age):
    import yt_dlp
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "extract_flat": True, "playlistend": 3}) as y:
        lst = y.extract_info(f"https://www.youtube.com/{handle}/streams", download=False)
    out = []
    for e in (lst.get("entries") or [])[:2]:
        if not e.get("id") or e.get("live_status") in ("is_live", "is_upcoming"):
            continue
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as y:
            info = y.extract_info(f"https://www.youtube.com/watch?v={e['id']}", download=False)
        ts = info.get("release_timestamp") or info.get("timestamp") or time.time()
        if time.time() - ts > max_age * 86400 or M.banned(info.get("title")):
            continue
        hints = [((p["start_time"] + p["end_time"]) / 2, int(p.get("value", 0) * 1000), "most replayed")
                 for p in sorted(info.get("heatmap") or [], key=lambda p: -p.get("value", 0))[:8]]
        out.append({"id": "ytvod:" + e["id"], "url": f"https://www.youtube.com/watch?v={e['id']}",
                    "title": info.get("title", ""), "platform": "YouTube", "handle": handle,
                    "duration": info.get("duration") or 0, "hints": hints})
    return out


# ---------------------------------------------------------------- analyse one replay

def download_audio(vod, work):
    import yt_dlp
    for p in work.glob("vod.*"):
        p.unlink()
    opts = {"outtmpl": str(work / "vod.%(ext)s"), "quiet": True, "no_warnings": True, "format": "ba/wa/w",
            "concurrent_fragment_downloads": 10, "retries": 5, "noprogress": True}
    limit = CFG.get("mine_max_hours", 8) * 3600
    if vod["duration"] and vod["duration"] > limit:
        opts["download_ranges"] = yt_dlp.utils.download_range_func([], [(0, limit)])
    with yt_dlp.YoutubeDL(opts) as y:
        y.download([vod["url"]])
    f = max(work.glob("vod.*"), key=lambda p: p.stat().st_size)
    log(f"  downloaded {f.stat().st_size / 1e6:.0f} MB")
    return M.load_audio(f)


def find_peaks(audio, vod, n):
    """Moments where the stream gets much louder than usual (screams, laughter, hype)."""
    import numpy as np
    lv = M.loudness(audio, step=1.0)
    if len(lv) < 120:
        return []
    # compare each second with the usual level of the surrounding 5 minutes
    k = 300
    pad = np.pad(lv, (k // 2, k // 2), mode="edge")
    base = np.array([np.median(pad[i:i + k]) for i in range(0, len(lv), 10)])
    base = np.repeat(base, 10)[:len(lv)]
    excite = np.convolve(lv - base, np.ones(4) / 4, mode="same")
    score = excite.copy()
    for t, views, _ in vod.get("hints") or []:  # viewer clips / most-replayed spots get a big boost
        i = int(t)
        if 0 <= i < len(score):
            score[max(0, i - 3):i + 3] += 12 + min(10, views / 50)
    order = np.argsort(-score)
    picks = []
    for i in order:
        if score[i] < 4:
            break
        if i < PRE or i > len(lv) - 10:
            continue
        if all(abs(i - p) > PRE + POST for p in picks):
            picks.append(int(i))
        if len(picks) >= n:
            break
    return sorted(picks)


def mine_vod(vod, name, work, existing):
    log(f"\n=== {name}: {vod['title'][:70]} ({vod['duration'] / 3600:.1f}h) {vod['url']}")
    audio = download_audio(vod, work)
    peaks = find_peaks(audio, vod, CFG.get("mine_windows_per_vod", 14))
    log(f"  {len(peaks)} hype moments to check")
    found = []
    rate = 16000
    for p in peaks:
        a, b = p - PRE, p + POST
        if any(m["vod"] == vod["id"] and abs(m["start"] - a) < 40 for m in existing + found):
            continue
        words = M.transcribe_audio(audio[a * rate:b * rate], CFG.get("mine_whisper_model", "base.en"))
        if len(words) < 8:
            continue
        lv = M.loudness(audio[a * rate:b * rate], step=0.5)
        import numpy as np
        spikes = [i * 0.5 for i in range(len(lv)) if lv[i] > float(np.median(lv)) + 10][:10]
        j = M.judge(name, vod["platform"], words, b - a, "", spikes, effort="low")
        if not j:
            log("  no AI answer; stopping this replay")
            break
        log(f"  {M.ts(a)} score {j['score']:.0f}: {j['why'][:90]}")
        if j["score"] >= M.GOOD:
            found.append({"id": f"{vod['id']}@{int(a + j['start'])}", "vod": vod["id"], "url": vod["url"],
                          "platform": vod["platform"], "handle": vod["handle"], "name": name,
                          "start": round(a + j["start"], 2), "end": round(a + j["end"], 2),
                          "score": j["score"], "why": j["why"], "hook": j["hook"], "title": j["title"],
                          "description": j["description"], "hashtags": j["hashtags"], "emphasis": j["emphasis"],
                          "emojis": [{"t": round(a + e["t"], 2), "e": e["e"]} for e in j["emojis"]],
                          "found": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")})
    return found


# ---------------------------------------------------------------- main

def main():
    st = M.load_state()
    moments = M.load_json(M.MOMENTS_FILE, [])
    work = Path(tempfile.mkdtemp(prefix="mine-"))
    max_age = CFG.get("mine_vod_max_age_days", 4)
    budget = CFG.get("mine_vods_per_run", 3)
    streamers = CFG["streamers"]
    n = len(streamers)
    start_turn = st.get("mine_turn", 0)
    done, new = 0, []
    t0 = time.time()
    for k in range(n):
        if done >= budget or time.time() - t0 > CFG.get("mine_max_minutes", 45) * 60:
            break
        s = streamers[(start_turn + k) % n]
        vods = []
        for src in s["sources"]:
            try:
                vods += {"twitch": twitch_vods, "kick": kick_vods, "youtube": youtube_vods}[src["platform"]](src["handle"], max_age)
            except Exception as e:
                log(f"skip {s['name']} ({src['platform']}): {e}")
        vods = [v for v in vods if v["id"] not in st["mined"]]
        if not vods:
            log(f"{s['name']}: no new replays")
            continue
        vod = vods[0]
        try:
            got = mine_vod(vod, s["name"], work, moments + new)
            new += got
            log(f"  -> {len(got)} good moment(s)")
        except Exception as e:
            log(f"  replay failed: {e}")
        st["mined"].append(vod["id"])
        st["mine_turn"] = (start_turn + k + 1) % n
        done += 1
        for p in work.glob("vod.*"):
            p.unlink()
    moments += new
    moments.sort(key=lambda m: -m["score"])
    M.save_json(M.MOMENTS_FILE, moments[:60])
    M.save_state(st)
    log(f"\nFound {len(new)} new moments. {len(moments)} waiting to be posted.")
    if new:
        best = "\n".join(f"- {m['name']}: {m['title']} ({m['score']:.0f}/10)" for m in new[:5])
        M.notify("Jarvis found new Shorts material", f"{len(new)} new moments from replays:\n{best}", priority=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
