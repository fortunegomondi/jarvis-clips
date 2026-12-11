# Jarvis Shorts: setup (about 20 minutes, all free, no card)

Three times a day, Jarvis:
1. finds the most-watched new clip from your streamers (Kai Cenat, Lacy, Marlon on Twitch; N3on and Lacy on
   Kick; IShowSpeed's most-replayed stream moment on YouTube), taking turns so the channel stays varied,
2. picks the best part (max 58 seconds) and turns it into a vertical Short: big hook text at the top, the stream
   in the middle, word-by-word captions, credit to the streamer,
3. writes a clickable title, description and hashtags,
4. sends it to your phone through ntfy (the same app that rings you for emails).

It runs on **GitHub Actions**, which is free. Your laptop and phone don't need to be on.

Jarvis skips gambling and casino clips (slots, Stake, etc.). YouTube removes Shorts that promote casinos,
and that can get the channel struck.

---

## 1. Make a GitHub account and the repository (5 min)
1. Go to **github.com** and sign up (free).
2. Top right **+** → **New repository**. Name: `jarvis-clips`. Choose **Public** (Actions are then unlimited and
   free, and your phone can download the videos). Tick **Add a README file**. → **Create repository**.
3. **Add file → Upload files**. Drag in everything from the `jarvis-clips` folder **except** the `.github`
   folder: `make_short.py`, `youtube_upload.py`, `config.json`, `queue.txt`, `state.json`, `requirements.txt`,
   `.gitignore`, and the `fonts` folder. → **Commit changes**.
4. **Add file → Create new file**. In the name box type exactly `.github/workflows/shorts.yml` (the slashes make
   the folders). Paste in the contents of `shorts.yml`. → **Commit changes**.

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
2. Click **Make a Short** on the left → **Run workflow** → **Run workflow**.
3. Wait 3-5 minutes. A green tick means it worked, and your phone gets a notification "New Short: ...".
   A red cross: click it and send me a screenshot of the step that failed.

After that it runs by itself at **14:17, 18:17 and 22:17** Kenya time.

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
- **Free limits:** Groq ~1000 requests/day (Jarvis uses 1 per Short). GitHub Actions: unlimited on a public repo.
- **Making it fully automatic:** see `AUDIT.md`.
