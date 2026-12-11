"""Uploads a Short to your YouTube channel. Only used when config.json has "auto_upload": true and the
YT_CLIENT_ID, YT_CLIENT_SECRET and YT_REFRESH_TOKEN secrets are set (see AUDIT.md).

Until Google approves your project in the YouTube API audit, YouTube keeps every video uploaded this way
private. So leave auto_upload off until then."""
import json, os

import requests


def token():
    r = requests.post("https://oauth2.googleapis.com/token", timeout=30, data={
        "client_id": os.environ["YT_CLIENT_ID"], "client_secret": os.environ["YT_CLIENT_SECRET"],
        "refresh_token": os.environ["YT_REFRESH_TOKEN"], "grant_type": "refresh_token"})
    r.raise_for_status()
    return r.json()["access_token"]


def upload(path, title, description, tags, privacy="private"):
    h = {"Authorization": f"Bearer {token()}"}
    meta = {"snippet": {"title": title[:100], "description": description[:4900],
                        "tags": [t.lstrip("#") for t in tags][:15], "categoryId": "24"},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}}
    size = os.path.getsize(path)
    r = requests.post("https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
                      headers={**h, "Content-Type": "application/json; charset=UTF-8",
                               "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)},
                      data=json.dumps(meta), timeout=60)
    r.raise_for_status()
    with open(path, "rb") as f:
        up = requests.put(r.headers["Location"], headers={**h, "Content-Type": "video/mp4"}, data=f, timeout=600)
    up.raise_for_status()
    return up.json()["id"]
