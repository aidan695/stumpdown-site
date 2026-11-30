# stumpdown.org

Static site for Stumpdown, a proposed citywide Portland music and culture festival.

- `public/` is the site Cloudflare Pages serves (build command: none; output directory: `public`).
- `public/index.html` is built from the Stumpdown working files (`build_site.py`); edit there and copy it in.
- `scripts/fetch_events.py` runs daily via GitHub Actions (`.github/workflows/daily-calendar.yml`), reads `data/venues.json`, and writes `public/data/events-live.json`. Each commit triggers a Cloudflare Pages redeploy.
- `data/feeds.json` lets you add a known iCal feed or ticketing page for a venue whose site has no readable calendar.

Run locally: `pip install requests beautifulsoup4 python-dateutil && python scripts/fetch_events.py`
