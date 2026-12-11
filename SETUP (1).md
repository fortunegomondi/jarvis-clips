# Jarvis Shorts: setup (about 20 minutes, all free, no card)

> **Already running the first version?** Do **"Upgrading to version 2"** at the bottom instead.

**Twice a day** Jarvis searches your streamers' **full stream replays**. It finds the loudest, most hyped moments
and the spots viewers clipped, listens to each one, and asks the AI whether it makes sense on its own and has a
real payoff. Only moments scoring 7/10 or more are kept.

**Three times a day** it makes a Short from the best moment it has (or a new viewer clip, with the lead-up added
so it makes sense). Each Short gets:
- **framing for a phone:** follows the streamer's face full-screen, or facecam-on-top/gameplay-below for gaming
- **dead air cut out**, so it moves fast
- **a hook card** for the first 3 seconds that teases the real payoff
- **bouncy word-by-word captions** (yellow on the word being said, key words in green), with emoji pops
- **slurs muted and swear words starred**, so the channel stays monetizable
- a title, description, hashtags and credit to the streamer

Then it sends the Short to your phone through ntfy.

It runs on **GitHub Actions**, which is free. Your laptop and phone don't need to be on. Jarvis skips gambling and
casino content: YouTube removes Shorts that promote casinos, and that can get the channel struck.

---

## 1. Make a GitHub account and the repository (5 min)
1. Go to **github.com** and sign up (free).
2. Top right **+** → **New repository**. Name: `jarvis-clips`. Choose **Public** (Actions are then unlimited and
   free, and your phone can download the videos). Tick **Add a README file**. → **Create repository**.
3. **Add file → Upload files**. Drag in everything from the `jarvis-clips` folder **except** the `.github`
   folder: `make_short.py`, `mine.py`, `youtube_upload.py`, `config.json`, `queue.txt`, `state.json`,
   `moments.json`, `requirements.txt`, `.gitignore`, and the `fonts` folder (4 files). → **Commit changes**.
4. **Add file → Create new file**. In the name box type exactly `.github/workflows/shorts.yml` (the slashes make
   the folders). Paste in the contents of `shorts.yml`. → **Commit changes**.
5. Do the same for `.github/workflows/mine.yml` with the contents of `mine.yml`.

## 2. Get a free Twitch key (3 min)
Needed for Kai Cenat, Lacy and Marlon's Twitch clips.
1. Log in at **twitch.tv** (make an account if you need one). Twitch requires **two-factor authentication**
   for developers: Settings → Security and Privacy → Set Up Two-Factor Authentication.
2. Go to **dev.twitch.tv/console** → **Register Your Application**.
   - Name: anything unique, e.g. `jarvis-clips-` plus a few random letters
   - OAuth Redirect URLs: `http://localhost`
   - Category: **Application Integration**. Client type: **Confidential**
   - → **Create**.
3. Click **Manage** on your app. Copy the **Client ID**. Click **New Secret** and copy the **Client Secret**.

## 3. Give Jarvis its keys (3 min)
In your `jarvis-clips` repository: **Settings → Secrets and variables → Actions → New repository secret**.
Add these four, one at a time (name exactly as written):

| Name | Value |
|---|---|
| `TWITCH_CLIENT_ID` | the Client ID from step 2 |
| `TWITCH_CLIENT_SECRET` | the Client Secret from step 2 |
| `GROQ_API_KEY` | your Groq key (the same `gsk_...` key Jarvis uses) |
| `NTFY_TOPIC` | your ntfy topic (the same one Jarvis rings you on) |

## 4. Switch it on and test (5 min)
1. Click the **Actions** tab. If asked, click **I understand my workflows, go ahead and enable them**.
2. Click **Find moments in replays** on the left → **Run workflow** → **Run workflow**. This takes 15-40
   minutes. When it's done your phone gets "Jarvis found new Shorts material".
3. Then click **Make a Short** → **Run workflow**. Wait 5-10 minutes for "New Short (8/10): ...".
   A red cross: click it and send me a screenshot of the step that failed.

After that it runs by itself: replays are searched at **09:41 and 21:41**, Shorts are made at **14:17, 18:17 and
22:17** (Kenya time).

## 5. Posting a Short (30 seconds each)
1. On the notification, tap **Get video**. When it has downloaded, tap it → **Share** → **YouTube** → **Short**.
   (Or long-press the notification first to copy the title and description.)
2. Paste the title. In **Add description**, paste the rest.
3. **Altered or synthetic content:** No (it's real footage). **Audience:** No, it's not made for kids.
4. **Upload**, or under Visibility choose **Schedule** to post it later. Most of these streamers' viewers are in
   the US, who are most active from about 22:00 to 05:00 Kenya time.

Each video is also saved on GitHub: your repository → **Releases** (the newest 40 are kept).

---

## Choosing clips yourself
Edit **queue.txt** on GitHub (open it → ✏️ → paste links → Commit). Jarvis always uses queued links first,
top line first, then removes them from the list. One link per line:
```
https://www.twitch.tv/kaicenat/clip/SomeClipName
https://kick.com/n3on/clips/clip_01ABC...
https://www.youtube.com/watch?v=XXXXXXXX 1:02:10-1:02:55 | IShowSpeed
```
For long YouTube streams, add the start and end time. Add `| Name` to set the credit.

## Changing things (edit config.json on GitHub)
- **Streamers:** add or remove entries in `"streamers"`. Platforms: `twitch`, `kick`, `youtube`. The handle is
  the name in their channel link (`twitch.tv/kaicenat` → `kaicenat`; YouTube uses `@Handle`).
- **`max_seconds`**: longest Short (58). **`min_views`**: ignore clips with fewer views.
- **`hashtags`**: added to every Short.
- **More or fewer per day:** in `.github/workflows/shorts.yml` change `17 11,15,19 * * *`. The second number list is
  the hours in UTC (Kenya time minus 3). E.g. `17 8,11,15,19,22 * * *` makes 5 a day.

## Good to know
- **IShowSpeed (YouTube)** is the least reliable: YouTube sometimes blocks downloads from GitHub's computers.
  When that happens Jarvis just uses the other streamers. You can queue Speed links yourself.
- **Captions** come from free speech recognition. Streamers talk fast and over each other, so a few words
  will be wrong.
- **Rules that keep the channel alive:** only post streamers who said yes (keep proof of the permission,
  e.g. a screenshot of the clipping program), always credit them (Jarvis does this), and stay away from
  gambling clips. If a streamer withdraws permission, delete them from config.json.
- **Free limits:** each replay search uses about 15-40 AI requests and each Short 1-5. That fits in Groq's free
  daily limit. If Groq says it's busy, Jarvis waits and carries on. GitHub Actions: unlimited on a public repo.
- **Settings in config.json:** `min_score` (7 = only post solid moments; raise to 8 to be pickier),
  `caption_highlight` / `caption_emphasis` (caption colours), `caption_size`, `censor_captions`,
  `mine_vods_per_run` (replays checked each search).
- **Making it fully automatic:** see `AUDIT.md`.

---

## Talk to Jarvis about your Shorts
Jarvis (your phone app) can check on the Shorts, make one on the spot, and queue clips you send it:
*"How are the Shorts doing?"*, *"Make a Short now"*, *"Clip this: https://kick.com/n3on/clips/..."*,
*"Look through the latest streams for new moments."*

To connect it (5 min):
1. On GitHub: your profile picture → **Settings** → **Developer settings** (bottom left) → **Personal access
   tokens** → **Fine-grained tokens** → **Generate new token**.
   - Name `jarvis`, Expiration **1 year**.
   - Repository access: **Only select repositories** → `jarvis-clips`.
   - Permissions → Repository permissions: **Actions: Read and write**, **Contents: Read and write**.
   - **Generate token**, then copy it (starts with `github_pat_`).
2. In **script.google.com** → Jarvis → ⚙️ Project Settings → Script properties, add:
   - `SHORTS_REPO` = `yourname/jarvis-clips` (e.g. `fortunegomondi/jarvis-clips`)
   - `GITHUB_TOKEN` = the token
3. Paste the new `Code.gs` into the script, save, then **Deploy → Manage deployments → ✏️ → New version → Deploy**.

## Upgrading to version 2
1. In your `jarvis-clips` repo, **Add file → Upload files** and drag in: `make_short.py`, `mine.py`,
   `requirements.txt`, `config.json`, `moments.json`, `.gitignore`, and the `fonts` folder (now 4 files: the new
   ones are `LuckiestGuy-Regular.ttf` and `LICENSE-LuckiestGuy.txt`). → **Commit changes** (it replaces the old ones).
2. Open `.github/workflows/shorts.yml` → ✏️ → select all → paste the new `shorts.yml` → **Commit changes**.
3. **Add file → Create new file** → name `.github/workflows/mine.yml` → paste `mine.yml` → **Commit changes**.
4. Do **step 4** above (run "Find moments in replays", then "Make a Short").
5. Optional: connect it to Jarvis (the section above).
