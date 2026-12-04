# stumpdown.org

Static site for Stumpdown, a proposed citywide Portland music and culture festival.

- `public/` is the site Cloudflare Pages serves (build command: none; output directory: `public`).
- `public/index.html` is built from the Stumpdown working files (`build_site.py`); edit there and copy it in.
- `scripts/fetch_events.py` runs daily via GitHub Actions (`.github/workflows/daily-calendar.yml`), reads `data/venues.json`, and writes `public/data/events-live.json`. Each commit triggers a Cloudflare Pages redeploy.
- `scripts/update_playlist.py` runs right after it: records each day's artists in `public/data/timemachine/<year>.json` (the Time Machine page) and, when the `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` and `SPOTIFY_REFRESH_TOKEN` secrets exist, creates a dated playlist per day and per week on the Stumpdown Spotify account. One-time connection: `/spotify-setup`.
- `public/index.html` is now edited directly in this repo (the old build files are gone).
- `data/feeds.json` lets you add a known iCal feed or ticketing page for a venue whose site has no readable calendar.

Run locally: `pip install requests beautifulsoup4 python-dateutil && python scripts/fetch_events.py`
