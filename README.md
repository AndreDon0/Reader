# Reader

Reader follows novel and comic releases and caches chapters on the server when opened. Sign in to resume reading across devices, import personal books, or use the language tools. The catalog and imports support Chinese, English, Russian, Japanese, Korean, French, German and Spanish.

Reader requires an account. Public registration is closed. Opening a page while signed out takes you to sign-in and returns you to the requested page after login. To add someone, run `uv run python create_user.py USERNAME` against the migrated database and enter the password at the prompts.

## Docker

Run from the repository root. One `compose.yaml` starts PostgreSQL, the website and the release updater. The web service runs Alembic after PostgreSQL is ready. The updater waits for the website and shares its downloaded files and covers.

For a new installation, generate passwords once. If you already have a `.env`, keep it and add only the missing keys with independent random values. The command below refuses to overwrite an existing file.

```sh
(umask 077; set -eC
  {
    printf 'POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 32)"
    printf 'DATABASE_PASSWORD=%s\n' "$(openssl rand -hex 32)"
    printf 'READER_SESSION_SECRET=%s\n' "$(openssl rand -hex 48)"
  } > .env
)
```

`POSTGRES_PASSWORD` is for the database administrator. `DATABASE_PASSWORD` is for the application role created on first initialization. Keep these values across restarts. For translations, also set `READER_LLM_BASE_URL` and `READER_LLM_MODEL` to a service reachable from Docker. The image downloads directly and does not include Xray.

**Storage.** A new Compose project starts with empty `database` and `content` volumes. It leaves the old `/srv/storage/reader/database` directory alone. To store new data on ZFS, set `READER_DB_PATH` and `READER_CONTENT_PATH` in `.env` to separate empty absolute directories before the first start. The content directory must be writable by UID 10001. The old database may contain accounts with access to the site, so use a fresh database for a private installation.

If switching from the old deployment, stop its web and updater services and run `docker compose down` in the old project first to release its ports and network. Then run the following in the updated checkout.

```sh
docker compose up -d --build --wait
docker compose exec web python create_user.py andrey
```

Choose your own username. The account command prompts for a password and only needs to run once per person. Open [Reader](http://127.0.0.1:8000/) and sign in. The updater polls new releases every five minutes. It does not import historical catalogs.

The website listens on host loopback port 8000 and PostgreSQL on loopback port 60209. For HTTPS, see [nginx-set-up.md](nginx-set-up.md). If the Docker subnet conflicts with another network, set `READER_NETWORK_PREFIX` to an unused private prefix such as `172.29.194` before starting.

Use `docker compose ps` to check the services, `docker compose logs -f web updater` to follow logs and `docker compose down` to stop them. Run `docker compose up -d --build --wait` after code changes. Avoid `down -v` unless you intend to delete the named volumes.

## Reading tools

- Set a default translation language under **Account**. The language menu in a chapter overrides it for that book in the current browser.
- Tap a word to see its meaning, pronunciation, usage and components. Switch to **Sentence** or **Bubble** to see its context from the same model response. Hold or Shift-click to translate the sentence directly.
- Select a phrase inside a paragraph and press Enter to study it. Adjust the edges with + and −, tap a component, listen at normal or slow speed, or ask about the passage. Playback uses voices available in the browser.
- **Easy Read** translates the title and paragraphs in order. **Pīnyīn** or **Pronunciation** adds readings above the original words. Stop, retry or return to Original at any time. Reloading a finished mode restores that view. New chapters open in Original.
- In comics, enable **Tap to translate** to scan nearby pages. Tap highlighted dialogue for a word or hold for the whole bubble. OCR runs on the Reader server. RapidOCR includes the main model and may fetch extra weights on the first Korean or Russian scan.
- **Library → Import a book** accepts TXT or EPUB up to 32 MB. Choose the source language and, if needed, the TXT encoding. Reader stores text in spine order for EPUB and detects chapter headings in TXT. Imports are private to the account. Reopening identical bytes resumes the existing book. Removal deletes its text, progress and saved translations.
- **Aa** adjusts the typeface, size, spacing, width, colors and tap behavior. These settings sync across devices.
- Tap the percentage or page count in the bottom bar to jump within a chapter. Enter a percentage for a novel or a page number for a comic, or drag the slider. The browser remembers the paragraph or page and the offset within it. Signed-in readers also sync that position to PostgreSQL for each mode and Easy Read language. A comic preview keeps your place locally until the completed chapter opens.

## Downloads

Opening a catalog chapter starts a download if the server needs a copy. For a comic you can start reading as pages arrive. On a book page, use the download icon beside a chapter to save it ahead of time. **Retry** restarts a failed chapter.

**Download all** saves the book and enables automatic downloads of future chapters for everyone using this Reader server. **Pause** lets the current chapter finish and keeps the saved files. Use **Resume all** to continue or **Retry missing** after a failed batch. The saved count checks this server’s files, even when automatic downloads are off.

## Translation service

The server sends the selected text, nearby context, book and chapter names, and any relevant question or previous answer to the configured OpenAI-compatible model. Easy Read also supplies the previous translated passage. All linguistic answers use this model. There is no dictionary or second translation provider. Successful results are cached per account, model, prompt, target and context. If the server is busy, cached answers still work and the original text remains available.

## Local setup and verification

Use Python 3.14, uv, Node.js with npm, and a development PostgreSQL database. Set these values in an untracked `.env` at the repository root. Replace the sample host, database credentials and secrets. Set a numeric `DATABASE_PORT` even for offline tests. Exported environment variables take precedence.

```dotenv
DATABASE_IP=127.0.0.1
DATABASE_PORT=5432
DATABASE_USERNAME=reader
DATABASE_NAME=reader_dev
DATABASE_PASSWORD=replace-with-development-password
READER_FILES_PATH=tmp/reader/files
READER_COVERS_PATH=tmp/reader/covers
READER_LLM_BASE_URL=http://your-lan-host:8081/v1
READER_LLM_MODEL=qwen4
READER_SESSION_SECRET=replace-with-a-persistent-random-secret
```

Each browser signs in for 30 days. PostgreSQL stores a hash of the device token and its expiry. Signing out ends the current session. Changing your password ends other sessions. Generate `READER_SESSION_SECRET` once with `python3 -c 'import secrets; print(secrets.token_hex(48))'` and keep it consistent across workers. Restarting Reader keeps sessions valid even if the secret is unset. Changing the secret invalidates existing cookies.

Set `READER_FILES_PATH` explicitly. The default `~/data` in `config.py` is a literal path, so use an absolute path for a directory in your home folder. Covers default to a sibling `covers` directory. `VPN_SUBSCRIPTION_URL` is optional for source downloads. Model calls use the configured address directly.

Keep the endpoint and model name in `.env`. Edit the timeout, concurrency, retry, temperature, thinking, token and passage limits directly in `config.py`. Restart FastAPI after changing either file.

First check the target database. Run Alembic against the development database before starting FastAPI.

```sh
uv sync --frozen
uv run python -c 'from config import DATABASE_URL; print(DATABASE_URL.render_as_string(hide_password=True))'
uv run alembic current
uv run alembic upgrade head
uv run alembic check
npm ci
npm run css
npm test
uv run fastapi dev main.py --host 127.0.0.1 --port 8000
```

In another terminal, run `uv run python create_user.py demo` once. Open [Reader](http://127.0.0.1:8000/login), sign in and import a short TXT. Try a word, a sentence, a follow-up question and Easy Read. Scroll, reload and verify the same paragraph returns. Jump to a comic page, reload and try a highlighted bubble. Change the type size, restart FastAPI and check the same account and settings are still active. Rebuild `static/css/style.css` with `npm run css` after template, script or style changes, or leave `npm run css:watch` running.

Revision `9b16c27e38f0` records each book’s latest release in `book_release`. PostgreSQL statement triggers refresh affected titles as chapters change, including bulk updates and deletes. The home page reads 12 releases at a time. Revision `5ea8d0b32bf1` adds device sessions and account reading preferences. Both revisions are required. On a disposable database only, run `uv run alembic downgrade 9b16c27e38f0`, then repeat `upgrade head` and `check` to test the latest migration. Downgrading deletes the saved sessions and preferences.

PostgreSQL also holds the catalog, library, progress, private books and study results. Downloaded catalog chapters, covers and OCR model weights stay on disk. Source code and model tuning remain in Python. The browser keeps a local copy of reading progress, preferences and per-book translation language overrides.

## Alternative systemd deployment

Run only one web service and updater per database. The existing Linux deployment runs from `/home/andredon/Reader` as `andredon`.
- reader_site.service — the web app: fastapi run main.py --host 0.0.0.0 --port 8000
- reader_update_new.service — the release updater: update_new.py (spawns xray for the VPN pool)

### Service commands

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

```sh
uv run pytest -q
uv run pytest -m db -q
npm test
```

The default Python suite runs offline. The `db` group exercises migrations, accounts, private imports, progress, OCR, caching and page timings on a migrated **development** database. Page probes use a temporary account and need catalog data for book and chapter measurements. Model tests use controlled responses. A live translation requires the configured server to accept inference requests at `/chat/completions`.

Use `-m live` only with a disposable copy of the database and chapter files. These source tests can delete and recreate catalog entries. The `slow` group crawls full catalogs. The `deployment` group checks the running systemd updater. None of those groups runs by default.

## To do list

- [x] Open chapters while they download, show elapsed time and stream available comic pages.
- [x] Fetch and cache novel covers. Keep the title visible while the image loads.
- [x] Show chapter navigation on tap or upward scroll. Link to the book, chapter list and adjacent chapters.
- [x] Offer **Start reading** and **Continue reading** on the book page. Show the last chapter and progress.
- [x] Show individual chapter download progress, saved files and retry controls.
- [x] Speed up the main screen with a PostgreSQL release cache, bounded pages and deferred covers.
- [x] Avoid scanning the entire reading history for every signed-in release page.
- [x] Restore the same paragraph or comic page on reload, including while pages are arriving.
- [x] Keep shared account and reading data in PostgreSQL, large downloads on disk and model tuning in Python.
- [x] Keep each browser signed in for 30 days across server restarts. Require a separate sign-in on a new device.
- [x] Provide a scalable site icon and a multi-size Chrome favicon.
- [x] Improve download controls with book totals, pause, resume and retry. Add a percentage or page jump to the reader.
