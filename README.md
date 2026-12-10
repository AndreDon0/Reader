# Project for learning how to read different languages.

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
journalctl -u reader_site.service -f
journalctl -u reader_update_new.service -f
```

## To do
- Change 'next' button on last chapter page to 'last chapter, return to book' button
- Make top and bottom for chapters jeneric, so they would stuck to screen and go away only after scrolling
- Add cover_path and indexes, so loading won't take so long
- Change last update date to '1 min', '1 hour'... instead of 17 Nov 2026