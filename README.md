# Project for learning how to read different languages.

It include site what download from other sites their new releases and display it in real time. After reader choosed their title for read, site download chapter and chapter after this from available sites and cache it.

Also it provide dictionary and helpfull AI assistant.


## Useful commands

```
npx @tailwindcss/cli -i ./static/css/input.css -o ./static/css/style.css --watch
```

```
uv run fastapi dev main.py
uv run fastapi dev main.py --host 0.0.0.0 --port 8000
```

```
sudo systemctl enable --now process_novgo.service
sudo systemctl disable --now process_novgo.service
journalctl -u reader_update_new.service -f
```

## To do
- Change 'next' button on last chapter page to 'last chapter, return to book' button
- Make top and bottom for chapters jeneric, so they would stuck to screen and go away only after scrolling
- Add cover_path and indexes, so loading won't take so long
- Change last update date to '1 min', '1 hour'... instead of 17 Nov 2026