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



# ---------- HTML listing adapter ----------
# Many venue sites (often fed by Etix, AXS, TicketWeb or DICE) print their
# show list as ordinary HTML: a repeated "event" block holding a date, a title
# and a ticket link. This reads those blocks without following ticket links.
MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec"
DATE_RES = [
    re.compile(r"\b(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)[a-z]*\.?,?\s+(" + MONTHS + r")[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?", re.I),
    re.compile(r"\b(" + MONTHS + r")[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\b", re.I),
    re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b"),
]
TIME_RE = re.compile(r"(?:show(?:time)?|starts?|music)\s*:?\s*(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m", re.I)
ANY_TIME_RE = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\b", re.I)
EVENT_CLASS = re.compile(r"(^|[\s_-])(event|show|gig|listing|performance|concert)s?([\s_-]|item|card|row|$)", re.I)
GENERIC = re.compile(r"^((buy |get )?tickets?|more info|details|rsvp|sold out|learn more|read more|view (event|details)|free|events?|tonight|today|upcoming( events| shows)?|calendar|(mon|tues|wednes|thurs|fri|satur|sun)day|(jan|febr)uary|march|april|may|june|july|august|(sept|nov|dec)ember|october)$", re.I)
MONTH_N = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}


def _parse_date(text, now):
    for rx in DATE_RES:
        m = rx.search(text)
        if not m:
            continue
        g = m.groups()
        try:
            if rx is DATE_RES[2]:
                mo, d, y = int(g[0]), int(g[1]), g[2]
                if not (1 <= mo <= 12 and 1 <= d <= 31):
                    continue
            else:
                mo, d, y = MONTH_N[g[0][:3].lower()], int(g[1]), g[2]
            y = int(y) + (2000 if y and len(y) == 2 else 0) if y else now.year
            day = dt.date(y, mo, d)
            if not g[2] and day < now.date() - dt.timedelta(days=60):
                day = dt.date(y + 1, mo, d)
            return day
        except (ValueError, KeyError):
            continue
    return None


def _parse_time(text):
    m = TIME_RE.search(text) or ANY_TIME_RE.search(text)
    if not m:
        return dt.time(0, 0)
    h, mi, ap = int(m.group(1)) % 12, int(m.group(2) or 0), m.group(3).lower()
    return dt.time(h + (12 if ap == "p" else 0), mi)


def html_events(soup, page_url):
    if soup is None:
        return []
    now = dt.datetime.now(TZ)
    cands = [el for el in soup.find_all(["li", "article", "div", "section", "tr"])
             if EVENT_CLASS.search(" ".join(el.get("class") or []))]
    out, used = [], set()
    # innermost first: drop containers that hold another candidate
    cset = set(map(id, cands))
    for el in cands:
        if any(id(c) in cset for c in el.find_all(["li", "article", "div", "section", "tr"])
               if EVENT_CLASS.search(" ".join(c.get("class") or [])) and c.get_text(strip=True)):
            inner = [c for c in el.find_all(["li", "article", "div", "section", "tr"])
                     if EVENT_CLASS.search(" ".join(c.get("class") or []))]
            # keep the outer block only if no inner block has its own date
            if any(_parse_date(c.get_text(" ", strip=True), now) for c in inner):
                continue
        text = el.get_text(" ", strip=True)
        if len(text) > 1500 or len(text) < 8:
            continue
        tnode = el.find(attrs={"datetime": True})
        day = None
        if tnode:
            dd = to_local(tnode["datetime"])
            day = dd.date() if dd else None
        day = day or _parse_date(text, now)
        if not day:
            continue
        title = None
        for sel in ["[class*=title]", "h1", "h2", "h3", "h4", "[class*=name]", "[class*=headliner]", "a"]:
            for node in el.select(sel):
                t = clean(node.get_text(" ", strip=True))
                if t and not GENERIC.search(t) and not _parse_date(t, now) and len(t) >= 3:
                    title = t
                    break
            if title:
                break
        if not title:
            continue
        link = None
        for a in el.find_all("a", href=True):
            if not a["href"].startswith(("#", "mailto:", "tel:", "javascript")):
                link = urljoin(page_url, a["href"])
                break
        start = dt.datetime.combine(day, _parse_time(text), TZ)
        key = (day, title.lower())
        if key in used:
            continue
        used.add(key)
        out.append({"title": title, "start": start, "url": link or page_url, "_text": text[:600]})
    return out if len(out) >= 2 else []   # one stray match is more likely noise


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
        evs = html_events(soup, page)
        if evs:
            return evs, "html", page
        note = "no machine-readable listing"
    return [], None, note if pages else "no url"


def _norm(t):
    return re.sub(r"[^a-z0-9]", "", (t or "").lower())


def resolve_shared(events, venues):
    """One show listed under several venues (shared calendars such as Portland'5 or city parks)
    is the same event. Keep it once, at the venue its own page names; otherwise at the first."""
    by_id = {v["id"]: v for v in venues}
    groups = {}
    for e in events:
        key = e["u"] if e.get("u") and urlparse(e["u"]).path not in ("", "/") else (e["s"][:16], e["t"].lower())
        groups.setdefault((key, e["s"][:16]), []).append(e)
    out, page_cache = [], {}
    for (_, _), grp in groups.items():
        vids = []
        for e in grp:
            if e["v"] not in vids:
                vids.append(e["v"])
        if len(vids) == 1:
            out.extend(grp[:1] if len(grp) > 1 else grp)
            continue
        pick = None
        url = grp[0].get("u")
        if url:
            if url not in page_cache:
                r, _ = get(url)
                txt = ""
                if r is not None:
                    soup = BeautifulSoup(r.text, "html.parser")
                    for tag in soup.select("nav, header, footer, script, style, [class*=menu], [class*=Menu]"):
                        tag.decompose()
                    txt = re.sub(r"\s+", " ", soup.get_text(" ")).lower()
                    m = re.search(r"\b(location|venue|where)\b[:\s]+(.{0,120})", txt)
                    if m:  # the event's own "Location: …" line wins over anything else on the page
                        txt = m.group(2) + " || " + txt
                page_cache[url] = txt
            text = page_cache[url]
            hits = [(text.find(by_id[v]["name"].lower()), v) for v in vids if by_id[v]["name"].lower() in text]
            if not hits:  # names like "Newmark Theatre (Hatfield Hall)": match the part before the bracket
                hits = [(text.find(by_id[v]["name"].split(" (")[0].lower()), v) for v in vids if by_id[v]["name"].split(" (")[0].lower() in text]
            if not hits:  # try the short form, e.g. "Schnitzer" or "Keller"
                for v in vids:
                    words = [w for w in re.findall(r"[a-z']+", by_id[v]["name"].lower()) if len(w) > 5 and w not in ("theatre", "theater", "auditorium", "concert", "center", "hatfield")]
                    for w in words:
                        if w in text:
                            hits.append((text.find(w), v))
                            break
            if hits:
                pick = sorted(hits)[0][1]
        e = dict(grp[0])
        e["v"] = pick if pick is not None else vids[0]
        if pick is None:
            host = urlparse(url or "").netloc.replace("www.", "")
            e["vn"] = "Portland Parks & Recreation" if "portland.gov" in host and "/parks" in (url or "") else (host or "Several venues")
        out.append(e)
    return out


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
            if start_of_today <= e["start"] < horizon and e["title"] and not GENERIC.search(e["title"].strip()):
                vid = v["id"]
                txt = (e.get("_text") or e["title"]).lower()
                if v["name"].lower() not in txt:
                    for other in venues:
                        n = other["name"].lower()
                        if other["id"] != vid and len(n) > 7 and n in txt:
                            vid = other["id"]
                            break
                events.append({"v": vid, "t": e["title"], "s": e["start"].isoformat(), "u": e["url"]})
                kept += 1
        status.append({"v": v["id"], "method": method, "found": kept, "note": None if method else note})
        print(f"{v['name']:<40} {method or '-':<7} {kept:>3}  {'' if method else note}", flush=True)
    events = resolve_shared(events, venues)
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
