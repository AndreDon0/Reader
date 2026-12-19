# Project for learning how to read different languages.

> Written partly by AI, reviewed by human

It include site what download from other sites their new releases and display it in real time. After reader choosed their title for read, site download chapter and chapter after this from available sites and cache it.

Also it provide dictionary and helpfull AI assistant.

## Services

Both services run from /home/andredon/Reader as user andredon and are enabled on boot:
- reader_site.service — the web app: fastapi run main.py --host 0.0.0.0 --port 8000
- reader_update_new.service — the release updater: update_new.py (spawns xray for the VPN pool)

## Useful commands

```
npx @tailwindcss/cli -i ./static/css/input.css -o ./static/css/style.css --watch
```

```
uv run fastapi dev main.py
uv run fastapi dev main.py --host 0.0.0.0 --port 8000
```

```
sudo systemctl enable --now reader_site.service reader_update_new.service
sudo systemctl disable --now reader_site.service reader_update_new.service
sudo systemctl restart reader_site.service reader_update_new.service
journalctl -u reader_site.service -f
journalctl -u reader_update_new.service -f
```

## Catalog downloads

Whole-site backfills run as one-shot units from the repo root:
- systemd/process_pigmh.service runs sites/process/pigmh.py (PIGMH category pages)
- systemd/process_uukan.service runs sites/process/uukan.py (UUKAN categories + completed books)

Links are cached in tmp/<site>_catalog.json and progress resumes from tmp/checkpoint.json, so an interrupted run continues where it stopped. A blocked crawl fails instead of caching an empty list. On failure the unit retries after five minutes; `systemctl stop` halts it.

Install and run once:

```
sudo cp systemd/process_pigmh.service systemd/process_uukan.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start process_pigmh.service process_uukan.service
journalctl -u process_pigmh.service -f
```

The crawls are long: UUKAN fetches hundreds of listing pages plus one pass per book.

## Tests

The suite probes every registered source against the live site and the real
database — the same code paths the deployed services use:

```
uv run pytest            # every source, except the slow catalog crawls
uv run pytest -m slow    # only the full catalog crawls (minutes, many requests)
```

- Destructive tests delete and re-create one book per source, but only books
  that no user follows, nobody has read, and auto-download is off.
- They need the same `.env` and database as the deployed services.
- A page the site refuses from this host (PIGMH's WAF, HTTP 403) makes the
  test skip with a reason, not fail.
- Load-time probes (`tests/test_load_times.py`) time every part of every
  site — landing, feed, search, book page, chapter page, first image — and
  print a table after the run.
- Page-load probes (`tests/test_page_load_times.py`) time every page of the
  web app itself — main, catalog, search, book, chapter, history, library,
  account — through TestClient (signed-in pages on a throwaway account that
  is removed after the run) and fail anything slower than one second.
- Updater service tests (`tests/test_updater_service.py`) watch the deployed
  pipeline, not just the code: the updater waits for the database at boot
  instead of crashing, pool workers are daemon threads (a crashed updater
  must exit so systemd can restart it), a subprocess with an unreachable
  database stays alive and logs, and the running service's log must stay
  fresh — a stale log fails with the restart command.

## To do list

All items done on 2026-12-14; kept for reference.

- [x] Chapter load marker / page-by-page opening — chapters download in the background: the page opens at once with a live progress panel (elapsed time, pages landed so far), comic pages stream in as they arrive, and a "Downloaded in Ns" marker follows the first load.
- [x] Covers for novels — the thumbnail server blackholes this host's IP, and the VPN pool silently dropped 8 of 9 subscription entries (XHTTP transport), leaving one flaky route. The pool now parses XHTTP, so covers fetch and cache again.
- [x] Chapter navigation — sticky top/bottom bars hide while scrolling down; a slight tap on the chapter toggles them; both bars carry a book-page link beside prev/Chapters/next.
- [x] "Start reading" / "continue reading" — the book page offers both; continue resumes the last read chapter and restores the reading position.
- [x] Download progress under chapters — the per-chapter download button starts a background job; a progress line under the chapter updates until it is cached.
- Slow load of main screen
- If I reload the site it should land on the same place in chapter what I read. Not in the start of it so I needed to scroll
- Move anything that will be better to live in db to db, and leave everithing what is not sutable in db in python hard code, or PC's files
- Don't ask to log in account every day. It is annoing. Do it onse a month or in new device