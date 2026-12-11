# Making uploads fully automatic (YouTube API approval)

YouTube keeps every video **private** if it was uploaded by an app Google hasn't reviewed. To have Jarvis post
Shorts publicly by itself, you set up a free Google Cloud project for uploading, then ask Google to review it
(the "YouTube API audit"). The review is free and usually takes **2-6 weeks**. Approval isn't guaranteed. Until
then, keep posting by hand (SETUP.md step 5).

Everything below is free. Creating a project and turning on the YouTube API does **not** need billing.
(The billing screen you saw before was for servers. Don't enable billing; skip anything that asks for it.)

---

## Part A: let Jarvis upload to your channel (15 min)

1. Go to **console.cloud.google.com**, signed in to the Google account that owns your YouTube channel.
   Top bar → project menu → **New project** → name `jarvis-shorts` → **Create**, then select it.
2. Search bar: **YouTube Data API v3** → **Enable**.
3. Left menu: **Google Auth Platform** (or "APIs & Services → OAuth consent screen") → **Get started**:
   - App name `Jarvis Shorts`, support email: yours → Audience: **External** → contact email: yours → **Create**.
   - **Audience** → **Publish app** → Confirm. (This stops your login expiring every 7 days. Google will show an
     "unverified app" warning when you log in; that's fine for your own account.)
4. **Clients** → **Create client** → type **Web application**, name `jarvis`.
   Under **Authorized redirect URIs** add: `https://developers.google.com/oauthplayground` → **Create**.
   Copy the **Client ID** and **Client secret**.
5. Go to **developers.google.com/oauthplayground**:
   - Click ⚙️ (top right) → tick **Use your own OAuth credentials** → paste the Client ID and secret.
   - Left side, in "Input your own scopes", type `https://www.googleapis.com/auth/youtube.upload` → **Authorize APIs**.
   - Choose your account (and your YouTube channel if asked) → **Advanced → Go to Jarvis Shorts (unsafe)** → **Allow**.
   - Click **Exchange authorization code for tokens**. Copy the **Refresh token**.
6. In your `jarvis-clips` repository → **Settings → Secrets and variables → Actions**, add:
   `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN`.
7. Edit `config.json`: set `"auto_upload": true` (leave `"upload_privacy": "private"` for now).
   Run the workflow once: the Short should appear in YouTube Studio as **private**. That proves it works and gives
   you a video to show in the review.

## Part B: ask Google to review it (20 min)

1. Add a privacy policy page: copy `privacy.html` into your Netlify `app` folder and redeploy it (Netlify →
   your site → Deploys → drag the folder). Your policy is then at `https://YOUR-SITE.netlify.app/privacy.html`.
2. Record a short screen video (phone screen recorder is fine, 1-2 minutes) showing: the GitHub Actions run, the
   finished Short, it appearing in YouTube Studio, and the credit in the description. Upload it to YouTube as
   **Unlisted** and copy the link.
3. Open the form: **support.google.com/youtube/contact/yt_api_form** → choose the **audit / quota extension** form.
4. Answer using the text below (change the bits in [brackets]).

**Organization / website:** Individual developer. Website: [https://YOUR-SITE.netlify.app]

**Project number:** Cloud console → ⚙️ Project settings → Project number.

**What does your app do?**
> Jarvis Shorts is a private tool that only I use. It edits livestream clips from streamers who have given me
> permission to clip their content (through their clipping programs) into vertical Shorts with captions, and
> uploads them to my own YouTube channel [@YOURCHANNEL]. Every video credits the original streamer and links to
> their channel.

**Which API features do you use?**
> Only videos.insert (upload) with the youtube.upload scope, for my own channel. No data is read from other
> users or channels.

**How many users?** 1 (myself). It is not offered to the public.

**Do you store YouTube data?** No. The tool doesn't download, store or display any YouTube API data. It only uploads
my own videos.

**Quota needed:** 6 uploads per day = about 10,000 units/day (the default). I am only asking for the audit so my
uploads aren't locked to private.

**Privacy policy:** https://YOUR-SITE.netlify.app/privacy.html

**Demo video:** [your unlisted link]

**Permission from creators:** If asked, attach screenshots showing you joined each streamer's clipping program
or their written permission.

5. Submit. Google replies by email. They often ask follow-up questions; send me their message and I'll help answer.

## When it's approved
Edit `config.json`: `"upload_privacy": "public"`. Jarvis then posts every Short by itself and just tells you
on your phone. If you'd still like to approve each one first, leave it `"private"`: tap the link in the
notification and switch it to Public in YouTube Studio.
