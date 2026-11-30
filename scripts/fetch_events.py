"""Daily venue calendar for stumpdown.org.

Reads data/venues.json (the Stumpdown venue index), visits each venue's own
events page, and collects upcoming shows from public, machine-readable
listings only:
  1. schema.org Event data (JSON-LD) embedded in the page
  2. iCalendar feeds the site advertises, or common feed URLs
     (WordPress "The Events Calendar" ?ical=1, Squarespace ?format=ical)

It respects robots.txt, identifies itself, waits between requests, and never
copies descriptions or images: each listing is just title, date and a link
back to the venue. Venues with no readable listing still appear on the site
with a link to their calendar.

Writes public/data/events-live.json.
"""
import json, re, sys, time, datetime as dt
from urllib.parse import urljoin, urlparse
from urllib import robotparser
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from dateutil import parser as dparse

TZ = ZoneInfo("America/Los_Angeles")
UA = "StumpdownCalendarBot/1.0 (+https://stumpdown.org/calendar-bot)"
DAYS_AHEAD = 14
DELAY = 1.0
TIMEOUT = 15
ROOT = __import__("pathlib").Path(__file__).resolve().parent.parent

S = requests.Session()
S.headers.update({"User-Agent": UA, "Accept-Language": "en-US"})
_robots = {}


def allowed(url):
    p = urlparse(url)
    base = f"{p.scheme}://{p.netloc}"
    if base not in _robots:
        rp = robotparser.RobotFileParser()
        try:
            r = S.get(base + "/robots.txt", timeout=TIMEOUT)
            rp.parse(r.text.splitlines() if r.status_code == 200 else [])
        except requests.RequestException:
            rp.parse([])
        _robots[base] = rp
    return _robots[base].can_fetch(UA, url)


def get(url):
    if not allowed(url):
        return None, "robots"
    try:
        r = S.get(url, timeout=TIMEOUT)
        time.sleep(DELAY)
        if r.status_code != 200:
            return None, f"http {r.status_code}"
        return r, None
    except requests.RequestException as e:
        return None, type(e).__name__


def to_local(s):
    if not s:
        return None
    try:
        d = dparse.parse(str(s))
    except (ValueError, OverflowError):
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=TZ)
    return d.astimezone(TZ)


def clean(t):
    return re.sub(r"\s+", " ", (t or "")).strip()[:140]


def jsonld_events(html, page_url):
    out = []
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
        except ValueError:
            continue
        stack = [data]
        while stack:
            x = stack.pop()
            if isinstance(x, list):
                stack.extend(x)
            elif isinstance(x, dict):
                if "@graph" in x:
                    stack.append(x["@graph"])
                if "itemListElement" in x:
                    stack.append(x["itemListElement"])
                if "item" in x and isinstance(x["item"], dict):
                    stack.append(x["item"])
                types = x.get("@type", [])
                types = types if isinstance(types, list) else [types]
                if any("Event" in str(t) for t in types) and x.get("startDate"):
                    start = to_local(x.get("startDate"))
                    if start:
                        out.append({"title": clean(x.get("name")),
                                    "start": start,
                                    "url": urljoin(page_url, x.get("url") or page_url)})
    return out, soup


def ics_events(text, page_url):
    out = []
    text = re.sub(r"\r?\n[ \t]", "", text)  # unfold lines
    for block in text.split("BEGIN:VEVENT")[1:]:
        f = {}
        for line in block.split("END:VEVENT")[0].splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                f.setdefault(k.split(";")[0].upper(), (k, v))
        if "DTSTART" not in f:
            continue
        k, v = f["DTSTART"]
        tzm = re.search(r"TZID=([^;:]+)", k)
        try:
            d = dt.datetime.strptime(v[:15], "%Y%m%dT%H%M%S") if "T" in v else dt.datetime.strptime(v[:8], "%Y%m%d")
        except ValueError:
            continue
        if v.endswith("Z"):
            d = d.replace(tzinfo=dt.timezone.utc)
        elif tzm:
            try:
                d = d.replace(tzinfo=ZoneInfo(tzm.group(1)))
            except Exception:
                d = d.replace(tzinfo=TZ)
        else:
            d = d.replace(tzinfo=TZ)
        title = f.get("SUMMARY", ("", ""))[1].replace("\\,", ",").replace("\\;", ";")
        url = f.get("URL", ("", page_url))[1] or page_url
        out.append({"title": clean(title), "start": d.astimezone(TZ), "url": url})
    return out


def feed_candidates(soup, page_url):
    c = []
    if soup is not None:
        for a in soup.find_all(["link", "a"], href=True):
            h = a["href"]
            if a.get("type") == "text/calendar" or re.search(r"(\?|&)ical=1|\.ics(\?|$)|webcal:", h):
                c.append(urljoin(page_url, h.replace("webcal://", "https://")))
        gen = soup.find("meta", attrs={"name": "generator"})
        g = (gen.get("content", "") if gen else "").lower()
        if "squarespace" in g:
            c.append(page_url.split("?")[0] + "?format=ical")
        if "wordpress" in g or "tribe-events" in str(soup)[:200000]:
            c.append(page_url.split("?")[0].rstrip("/") + "/?ical=1")
    seen, res = set(), []
    for u in c:
        if u not in seen:
            seen.add(u)
            res.append(u)
    return res[:3]


OVERRIDES = {}


def venue_events(v):
    """Return (events, method, note) for one venue."""
    for feed in OVERRIDES.get(v["name"], []):
        r, err = get(feed)
        if not r:
            continue
        if "BEGIN:VCALENDAR" in r.text[:2000]:
            evs = ics_events(r.text, v["events"] or feed)
            if evs:
                return evs, "ics", feed
        else:
            evs, _ = jsonld_events(r.text, feed)
            if evs:
                return evs, "jsonld", feed
    pages = [u for u in dict.fromkeys([v["events"], v["web"]]) if u]
    for page in pages:
        r, err = get(page)
        if not r:
            note = err
            continue
        evs, soup = jsonld_events(r.text, page)
        if evs:
            return evs, "jsonld", page
        for feed in feed_candidates(soup, page):
            fr, ferr = get(feed)
            if fr and "BEGIN:VCALENDAR" in fr.text[:2000]:
                evs = ics_events(fr.text, page)
                if evs:
                    return evs, "ics", feed
        note = "no machine-readable listing"
    return [], None, note if pages else "no url"


def main():
    venues = json.load(open(ROOT / "data" / "venues.json"))
    fp = ROOT / "data" / "feeds.json"
    if fp.exists():
        OVERRIDES.update({k: v for k, v in json.load(open(fp)).items() if not k.startswith("_")})
    now = dt.datetime.now(TZ)
    start_of_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    horizon = start_of_today + dt.timedelta(days=DAYS_AHEAD + 1)
    events, status = [], []
    only = set(sys.argv[1:])
    for v in venues:
        if only and v["name"] not in only:
            continue
        evs, method, note = venue_events(v)
        kept = 0
        for e in evs:
            if start_of_today <= e["start"] < horizon and e["title"]:
                events.append({"v": v["id"], "t": e["title"], "s": e["start"].isoformat(), "u": e["url"]})
                kept += 1
        status.append({"v": v["id"], "method": method, "found": kept, "note": None if method else note})
        print(f"{v['name']:<40} {method or '-':<7} {kept:>3}  {'' if method else note}", flush=True)
    events.sort(key=lambda e: (e["s"], e["v"]))
    # de-duplicate the same show listed twice
    seen, uniq = set(), []
    for e in events:
        k = (e["v"], e["s"][:16], e["t"].lower())
        if k not in seen:
            seen.add(k)
            uniq.append(e)
    out = {"updated": now.isoformat(timespec="minutes"), "days": DAYS_AHEAD,
           "events": uniq, "status": status}
    (ROOT / "public" / "data" / "events-live.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    ok = sum(1 for s in status if s["found"])
    print(f"\n{len(uniq)} events from {ok} of {len(status)} venues")


if __name__ == "__main__":
    main()
