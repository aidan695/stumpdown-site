"""Spotify playlists + Time Machine archive for stumpdown.org.

Runs every morning after fetch_events.py. It:
  1. Pulls likely artist names from the music listings in public/data/events-live.json.
  2. Records today's artists in the Time Machine archive (public/data/timemachine/<year>.json),
     so the site keeps a day-by-day and week-by-week record of who played Portland.
  3. If Spotify access is set up, keeps two kinds of playlist on the Stumpdown account:
       - one per day   ("Today in Portland · Thu Dec 3, 2026 · Stumpdown")
       - one per week  ("This Week in Portland · Nov 29–Dec 5, 2026 · Stumpdown", Sunday to Saturday)
     A new playlist is created for each new day and week; old ones are left alone and their
     links stay in the archive.
  4. Writes public/data/playlist.json for the This week page.

Spotify access (GitHub Actions secrets): SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET,
SPOTIFY_REFRESH_TOKEN. Without them the archive still records artists, with no playlists.
Uses the Web API as changed in February 2026 (search limit 10, /me/playlists, /playlists/{id}/items).
"""
import base64, datetime as dt, json, os, re, sys, time
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("America/Los_Angeles")
API = "https://api.spotify.com/v1"
TRACKS_PER_ARTIST = 2
MAX_WEEK_TRACKS = 200
TM_DIR = ROOT / "public/data/timemachine"
CACHE = ROOT / "data/spotify-cache.json"
HIT_DAYS, MISS_DAYS = 45, 10          # how long a Spotify match / a miss is trusted
MAX_LOOKUPS = 150                     # new Spotify searches per run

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
# "Alameda Dreamers   Tonight 7pm", "… Today 5pm", "… Sat 8:30 PM" left on the end by some listings
WHEN_TAIL = re.compile(r"\s+(?:today|tonight|tomorrow|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)\w*\.?"
                       r"(?:\s+\d{1,2}(?::\d{2})?\s*(?:am|pm))?\s*$|\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)\s*$", re.I)
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def artist_candidates(title):
    t = re.sub(r"\s+", " ", title).strip()
    if SKIP.search(t):
        return []
    t = WHEN_TAIL.sub("", t)
    t = LEAD.sub("", re.sub(r"\(.*?\)|\[.*?\]", " ", t))
    t = re.sub(r"\s+(solo|acoustic|duo|trio|band)\b.*$", "", TAIL.sub("", t), flags=re.I).strip(" -–—:|")
    head, *rest = SUPPORT.split(t, maxsplit=1)
    parts = [head] + (LISTSEP.split(rest[0]) if rest else [])   # commas split only the support list
    names = []
    for part in parts:
        part = WHEN_TAIL.sub("", part).strip(" -–—:|.\"'")
        if 2 <= len(part) <= 50 and not re.search(r"\b(night|party|dj set|residency|free|event)\b", part, re.I):
            names.append(part)
    return names


def norm(s):
    return re.sub(r"[^a-z0-9]+", "", s.lower().replace("&", "and").replace("the ", ""))


def upcoming_artists(data, venues, now, end):
    """Artists at music venues from early today until `end`, one entry per artist per day."""
    music = {v["id"]: v for v in venues if v.get("layer") == "music"}
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    seen, out = set(), []
    for e in data.get("events", []):
        if e["v"] not in music:
            continue
        when = dt.datetime.fromisoformat(e["s"])
        if not (start <= when < end):
            continue
        for name in artist_candidates(e["t"]):
            k = (norm(name), e["s"][:10])
            if k[0] and k not in seen:
                seen.add(k)
                out.append({"name": name, "venue": music[e["v"]]["name"], "when": e["s"], "url": e.get("u", "")})
    return out


# ---------- labels ----------
def day_label(d, year=True):
    return f"{DAYS[d.weekday()]} {MONTHS[d.month - 1]} {d.day}" + (f", {d.year}" if year else "")


def week_start(d):
    return d - dt.timedelta(days=(d.weekday() + 1) % 7)      # Sunday


def week_label(ws, year=True):
    we = ws + dt.timedelta(days=6)
    a = f"{MONTHS[ws.month - 1]} {ws.day}"
    b = f"{we.day}" if we.month == ws.month else f"{MONTHS[we.month - 1]} {we.day}"
    return f"{a}–{b}" + (f", {we.year}" if year else "")


# ---------- Time Machine archive ----------
def load_year(y):
    p = TM_DIR / f"{y}.json"
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {"year": y, "days": {}, "weeks": {}}


def save_year(tm):
    TM_DIR.mkdir(parents=True, exist_ok=True)
    tm["days"] = dict(sorted(tm["days"].items()))
    tm["weeks"] = dict(sorted(tm["weeks"].items()))
    (TM_DIR / f"{tm['year']}.json").write_text(json.dumps(tm, ensure_ascii=False, separators=(",", ":")))
    years = sorted(int(p.stem) for p in TM_DIR.glob("[0-9][0-9][0-9][0-9].json"))
    (TM_DIR / "index.json").write_text(json.dumps(
        {"years": years, "updated": dt.datetime.now(TZ).isoformat(timespec="minutes")}))


def record_day(tm, date, cands):
    """Add artists to a day (never removes: a show dropped from a venue feed mid-day stays on record)."""
    day = tm["days"].setdefault(date, {"pl": "", "artists": []})
    have = {norm(a["n"]) for a in day["artists"]}
    for c in cands:
        if norm(c["name"]) not in have:
            have.add(norm(c["name"]))
            day["artists"].append({"n": c["name"], "v": c["venue"], "u": c["url"]})
    return day


# ---------- Spotify ----------
def token():
    cid, sec, ref = (os.environ.get(k) for k in ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET", "SPOTIFY_REFRESH_TOKEN"))
    if not (cid and sec and ref):
        return None
    r = requests.post("https://accounts.spotify.com/api/token",
                      data={"grant_type": "refresh_token", "refresh_token": ref},
                      headers={"Authorization": "Basic " + base64.b64encode(f"{cid}:{sec}".encode()).decode()},
                      timeout=20)
    if r.status_code != 200:
        print(f"Spotify sign-in failed ({r.status_code}): {r.text[:200]}")
        return None
    return r.json()["access_token"]


def api(method, path, tok, **kw):
    r = None
    for _ in range(4):
        r = requests.request(method, API + path, headers={"Authorization": f"Bearer {tok}"}, timeout=20, **kw)
        if r.status_code == 429:
            wait = int(r.headers.get("Retry-After", "2")) + 1
            if wait > 60:
                break
            time.sleep(wait)
            continue
        break
    if r.status_code >= 400:
        raise requests.HTTPError(f"{method} {path} -> {r.status_code} {r.text[:200]}", response=r)
    return r.json() if r.content else {}


def lookup(name, tok, cache, today, budget):
    """Spotify artist + a couple of tracks for an exact artist-name match. Cached in data/spotify-cache.json."""
    k = norm(name)
    hit = cache.get(k)
    if hit:
        age = (today - dt.date.fromisoformat(hit["on"])).days
        if age < (HIT_DAYS if hit.get("tracks") else MISS_DAYS):
            return hit
    if budget[0] <= 0:
        return hit
    budget[0] -= 1
    res = api("GET", "/search", tok, params={"q": f'artist:"{name}"', "type": "track", "limit": 10, "market": "US"})
    entry = {"on": today.isoformat(), "tracks": []}
    for t in res.get("tracks", {}).get("items", []) or []:
        if not t:
            continue
        lead = (t.get("artists") or [{}])[0]
        if norm(lead.get("name", "")) != k:            # exact lead-artist name only, to avoid wrong matches
            continue
        if entry.get("id") and lead.get("id") != entry["id"]:
            continue                                    # a second act with the same name: keep the first
        entry.setdefault("id", lead.get("id"))
        entry.setdefault("name", lead.get("name"))
        entry.setdefault("url", (lead.get("external_urls") or {}).get("spotify", ""))
        if t["uri"] not in entry["tracks"] and len(entry["tracks"]) < TRACKS_PER_ARTIST:
            entry["tracks"].append(t["uri"])
    cache[k] = entry
    time.sleep(0.15)
    return entry


def set_items(pid, uris, tok):
    api("PUT", f"/playlists/{pid}/items", tok, json={"uris": uris[:100]})
    for i in range(100, len(uris), 100):
        api("POST", f"/playlists/{pid}/items", tok, json={"uris": uris[i:i + 100]})


def ensure_playlist(pid, name, desc, tok):
    if pid:
        try:
            api("PUT", f"/playlists/{pid}", tok, json={"name": name, "description": desc, "public": True})
            return pid
        except requests.RequestException as e:
            print("could not update playlist details:", e)
            return pid
    made = api("POST", "/me/playlists", tok, json={"name": name, "description": desc, "public": True})
    print("created playlist", name, made["id"])
    return made["id"]


def main():
    now = dt.datetime.now(TZ)
    today = now.date()
    ws = week_start(today)
    we_end = dt.datetime.combine(ws + dt.timedelta(days=7), dt.time(0), TZ)
    data = json.loads((ROOT / "public/data/events-live.json").read_text())
    from fetch_events import sync_ids   # ids follow the site's venue table
    venues = sync_ids(json.loads((ROOT / "data/venues.json").read_text()))
    manual = {}
    try:
        manual = json.loads((ROOT / "data/spotify.json").read_text())
    except (OSError, ValueError):
        pass

    rolling = upcoming_artists(data, venues, now, now + dt.timedelta(days=7))      # for the helper page
    this_week = [c for c in rolling if dt.datetime.fromisoformat(c["when"]) < we_end]
    todays = [c for c in rolling if c["when"][:10] == today.isoformat()]

    # --- archive: today's artists, and this week's record ---
    tm = load_year(today.year)
    day = record_day(tm, today.isoformat(), todays)
    wk_year = load_year(ws.year) if ws.year != today.year else tm
    week = wk_year["weeks"].setdefault(ws.isoformat(), {"end": (ws + dt.timedelta(days=6)).isoformat(), "pl": ""})

    # Week playlist order: today and the days still to come first, then earlier days this week.
    earlier = []
    for i in range((today - ws).days):
        d = ws + dt.timedelta(days=i)
        src = (load_year(d.year) if d.year != today.year else tm)["days"].get(d.isoformat(), {})
        earlier += [{"name": a["n"], "venue": a["v"], "when": d.isoformat(), "url": a.get("u", "")} for a in src.get("artists", [])]
    week_cands, seen = [], set()
    for c in this_week + earlier:
        if norm(c["name"]) not in seen:
            seen.add(norm(c["name"]))
            week_cands.append(c)

    out = {"updated": now.isoformat(timespec="minutes"), "mode": "manual",
           "playlist": week.get("pl", ""), "playlistLabel": week_label(ws, year=False),
           "today": day.get("pl", ""), "todayLabel": day_label(today, year=False),
           "candidates": len(week_cands), "artists": [],
           "week": [{"name": c["name"], "venue": c["venue"], "when": c["when"], "event": c["url"]} for c in rolling],
           "todayList": [{"name": c["name"], "venue": c["venue"], "when": c["when"], "event": c["url"]} for c in todays]}

    tok = token()
    if tok:
        out["mode"] = "auto"
        cache = {}
        try:
            cache = json.loads(CACHE.read_text())
        except (OSError, ValueError):
            pass
        budget = [MAX_LOOKUPS]
        try:
            def tracks_for(cands, limit):
                uris, matched = [], []
                for c in cands:
                    if len(uris) >= limit:
                        break
                    try:
                        hit = lookup(c["name"], tok, cache, today, budget)
                    except requests.RequestException as e:
                        print("skip", c["name"], e)
                        continue
                    if hit and hit.get("tracks"):
                        uris += [u for u in hit["tracks"] if u not in uris]
                        matched.append((c, hit))
                return uris[:limit], matched

            # today
            t_uris, t_matched = tracks_for(todays, 100)
            for c, hit in t_matched:
                for a in day["artists"]:
                    if norm(a["n"]) == norm(c["name"]):
                        a["sp"] = hit.get("url", "")
            if t_uris:
                day["pl"] = ensure_playlist(day.get("pl", ""), f"Today in Portland · {day_label(today)} · Stumpdown",
                                            f"Artists playing Portland venues on {day_label(today)}, from the live calendar at "
                                            f"stumpdown.org. Matched by artist name, so the odd namesake may sneak in.", tok)
                set_items(day["pl"], t_uris, tok)
            out["today"] = day.get("pl", "")

            # this week (Sunday to Saturday)
            w_uris, w_matched = tracks_for(week_cands, MAX_WEEK_TRACKS)
            if w_uris:
                week["pl"] = ensure_playlist(week.get("pl", ""), f"This Week in Portland · {week_label(ws)} · Stumpdown",
                                             f"Artists playing Portland venues the week of {week_label(ws)}, updated daily from "
                                             f"stumpdown.org. Past weeks: stumpdown.org/#timemachine. Matched by artist name, "
                                             f"so the odd namesake may sneak in.", tok)
                set_items(week["pl"], w_uris, tok)
            out["playlist"] = week.get("pl", "")
            out["artists"] = [{"name": hit.get("name") or c["name"], "spotify": hit.get("url", ""), "venue": c["venue"],
                               "when": c["when"], "event": c["url"]} for c, hit in w_matched]
            print(f"today: {len(t_matched)} of {len(todays)} artists matched, {len(t_uris)} tracks; "
                  f"week: {len(w_matched)} of {len(week_cands)}, {len(w_uris)} tracks; {MAX_LOOKUPS - budget[0]} new lookups")
        except requests.RequestException as e:
            print("Spotify update failed:", e)
            out["mode"] = "error"
        CACHE.write_text(json.dumps(dict(sorted(cache.items())), ensure_ascii=False, separators=(",", ":")))
    else:
        print(f"{len(week_cands)} artists this week, {len(todays)} today; no Spotify access, archive only")

    # No playlist for this week yet (manual mode, or nothing matched): show the most recent one, with its own label.
    if not out["playlist"]:
        past = [(k, w) for y in sorted({ws.year, ws.year - 1}, reverse=True)
                for k, w in sorted(load_year(y)["weeks"].items() if y != tm["year"] else tm["weeks"].items(), reverse=True)
                if w.get("pl")]
        if past:
            k, w = past[0]
            out["playlist"], out["playlistLabel"] = w["pl"], week_label(dt.date.fromisoformat(k), year=False)
        elif manual.get("playlist"):
            out["playlist"] = manual["playlist"]

    save_year(tm)
    if wk_year is not tm:
        save_year(wk_year)
    (ROOT / "public/data/playlist.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
