"""Weekly Spotify playlist for stumpdown.org: "This Week in Portland".

Reads public/data/events-live.json (written by fetch_events.py), pulls likely
artist names out of the next 7 days of music listings, finds each artist on
Spotify by exact name, and replaces the playlist with up to two top tracks per
artist. Writes public/data/playlist.json so the site can show the embed and
which artists made it in.

Needs these environment variables (GitHub Actions secrets):
  SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET, SPOTIFY_REFRESH_TOKEN, SPOTIFY_PLAYLIST_ID
Without them it only writes the artist list and exits quietly.
"""
import base64, datetime as dt, json, os, re, sys, time
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("America/Los_Angeles")
API = "https://api.spotify.com/v1"
TRACKS_PER_ARTIST = 2
MAX_TRACKS = 100

# Listings that are clearly not a band or artist.
SKIP = re.compile(r"\b(tour of|history|art tour|pub\b|trivia|karaoke|open mic|comedy|jam\b|jam session|santa|"
                  r"showcase|drag|burlesque|preview|workshop|class|lesson|market|brunch|bingo|movie|film|"
                  r"screening|tea dance|dance party|members|fundraiser|benefit|science|demo day|storytime|"
                  r"tribute|plays the|celebration of|happy hour|presents? demo)\b", re.I)
SUPPORT = re.compile(r"\s+(?:w/|with|ft\.?|feat\.?|featuring|plus|\+|and special guests?|support from)\s+", re.I)
LISTSEP = re.compile(r"\s*,\s*|\s*/\s*|\s+&\s+(?=[A-Z])")
TAIL = re.compile(r"\s*(?:[:\-–—|]\s*.*\b(?:tour|album release|record release|release show|anniversary|live)\b.*"
                  r"|\(.*?\)|\[.*?\]|\*+.*|@.*|\s+tour\b.*|\s+live\b.*|\s+presents?\b.*)$", re.I)
LEAD = re.compile(r"^(?:an evening with|evening with|live:|presenting|celebrating)\s+", re.I)


def artist_candidates(title):
    t = re.sub(r"\s+", " ", title).strip()
    if SKIP.search(t):
        return []
    t = LEAD.sub("", re.sub(r"\(.*?\)|\[.*?\]", " ", t))
    t = re.sub(r"\s+(solo|acoustic|duo|trio|band)\b.*$", "", TAIL.sub("", t), flags=re.I).strip(" -–—:|")
    head, *rest = SUPPORT.split(t, maxsplit=1)
    parts = [head] + (LISTSEP.split(rest[0]) if rest else [])   # commas split only the support list
    names = []
    for part in parts:
        part = part.strip(" -–—:|.\"'")
        if 2 <= len(part) <= 50 and not re.search(r"\b(night|party|dj set|residency|free|event)\b", part, re.I):
            names.append(part)
    return names


def week_artists(data, venues):
    music = {v["id"]: v for v in venues if v.get("layer") == "music"}
    now = dt.datetime.now(TZ)
    end = now + dt.timedelta(days=7)
    seen, out = set(), []
    for e in data.get("events", []):
        if e["v"] not in music:
            continue
        when = dt.datetime.fromisoformat(e["s"])
        if not (now - dt.timedelta(hours=6) <= when < end):
            continue
        for name in artist_candidates(e["t"]):
            k = name.lower()
            if k not in seen:
                seen.add(k)
                out.append({"name": name, "venue": music[e["v"]]["name"], "when": e["s"], "url": e["u"]})
    return out


def token():
    cid, sec, ref = (os.environ.get(k) for k in ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET", "SPOTIFY_REFRESH_TOKEN"))
    if not (cid and sec and ref):
        return None
    r = requests.post("https://accounts.spotify.com/api/token",
                      data={"grant_type": "refresh_token", "refresh_token": ref},
                      headers={"Authorization": "Basic " + base64.b64encode(f"{cid}:{sec}".encode()).decode()},
                      timeout=20)
    r.raise_for_status()
    return r.json()["access_token"]


def api(method, path, tok, **kw):
    for _ in range(4):
        r = requests.request(method, API + path, headers={"Authorization": f"Bearer {tok}"}, timeout=20, **kw)
        if r.status_code == 429:
            time.sleep(int(r.headers.get("Retry-After", "2")) + 1)
            continue
        r.raise_for_status()
        return r.json() if r.content else {}
    r.raise_for_status()


def norm(s):
    return re.sub(r"[^a-z0-9]+", "", s.lower().replace("&", "and").replace("the ", ""))


def find_artist(name, tok):
    res = api("GET", "/search", tok, params={"q": f'artist:"{name}"', "type": "artist", "limit": 5})
    for a in res.get("artists", {}).get("items", []):
        if norm(a["name"]) == norm(name):   # exact name only, to avoid wrong matches
            return a
    return None


def main():
    data = json.loads((ROOT / "public/data/events-live.json").read_text())
    venues = json.loads((ROOT / "data/venues.json").read_text())
    cands = week_artists(data, venues)
    manual = {}
    try:
        manual = json.loads((ROOT / "data/spotify.json").read_text())
    except (OSError, ValueError):
        pass
    out = {"updated": dt.datetime.now(TZ).isoformat(timespec="minutes"),
           "playlist": os.environ.get("SPOTIFY_PLAYLIST_ID", "") or manual.get("playlist", ""),
           "today": manual.get("today", ""),
           "mode": "auto", "candidates": len(cands), "artists": [],
           "week": [{"name": c["name"], "venue": c["venue"], "when": c["when"], "event": c["url"]} for c in cands],
           "todayList": [{"name": c["name"], "venue": c["venue"], "when": c["when"], "event": c["url"]} for c in cands
                         if c["when"][:10] == dt.datetime.now(TZ).strftime("%Y-%m-%d")]}
    tok = token()
    if not tok or not out["playlist"]:
        out["mode"] = "manual"
        print(f"{len(cands)} artist candidates; no Spotify API access, wrote list for manual curation")
        (ROOT / "public/data/playlist.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
        return
    uris = []
    for c in cands:
        if len(uris) >= MAX_TRACKS:
            break
        try:
            a = find_artist(c["name"], tok)
            if not a:
                continue
            top = api("GET", f"/artists/{a['id']}/top-tracks", tok, params={"market": "US"}).get("tracks", [])
            picked = [t["uri"] for t in top[:TRACKS_PER_ARTIST]]
            if not picked:
                continue
            uris += picked
            out["artists"].append({"name": a["name"], "spotify": a["external_urls"]["spotify"],
                                   "venue": c["venue"], "when": c["when"], "event": c["url"]})
        except requests.RequestException as e:
            print("skip", c["name"], e)
    uris = uris[:MAX_TRACKS]
    pid = out["playlist"]
    api("PUT", f"/playlists/{pid}/tracks", tok, json={"uris": uris})
    first = dt.datetime.now(TZ).strftime("%b %-d")
    api("PUT", f"/playlists/{pid}", tok, json={
        "description": f"Artists playing Portland venues this week, updated daily from stumpdown.org. Week of {first}. "
                       f"Matched by artist name, so the odd namesake may sneak in."})
    (ROOT / "public/data/playlist.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    print(f"{len(out['artists'])} of {len(cands)} candidates matched on Spotify; {len(uris)} tracks")


if __name__ == "__main__":
    main()
