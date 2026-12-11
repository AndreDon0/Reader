# Repository rules

- Keep this file short and easy to read.
- Keep changes inside this repository. Ask the user before making changes to Docker, `/srv/`, or anything outside the repository.
- Tell the user about any changes unrelated to the website or to adding a new source.
- Commit your changes when you finish.
- Keep the changes and new files as minimal as possible.

## Project structure

- `migrations/` contains Alembic database migrations.
- `sites/` contains the code that downloads content from source sites. Use the user-authored `sites/manhuazhan.py` from commit `b459609` as a reference.
- `utils/` contains helpers that make the code easier to read. Consider extracting a helper when similar logic appears in two places.
- `tests/` - folder for tests.
- Use a model with strong frontend and UI development skills for changes to `static/`, `templates/`, `web/`, and other website files.

## Notes

- Document local verification in `README.md`. Cover starting FastAPI, rebuilding Tailwind CSS after frontend changes, and checking Alembic migrations against a development database.
- Register new sources in `sites/registry.py` and verify that the release updater (`update_new.py`) picks them up.
- `update_new.py` only polls new releases. When asked to download a whole site, run its catalog processor under `sites/process/` from the repo root, e.g. `uv run python -m sites.process.novgo` for NOVGO; it caches links in `tmp/` and resumes from `tmp/checkpoint.json`.
