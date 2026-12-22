# Publish Reader with Docker and Nginx

This guide uses a Debian or Ubuntu server with Nginx on the host. Replace `reader.example.com` everywhere with your domain. Nginx handles HTTPS. Docker runs Reader and PostgreSQL on a dedicated network.

**Reader requires sign-in.** Public registration is closed. Only the login form, its stylesheet and icons are public. Reader checks the session before serving the catalog, search results, covers or chapters, and before starting downloads. No separate Nginx password is needed.

## 1. Prepare the host

- Point the DNS A record at the server. Add AAAA only if IPv6 works. Forward TCP 80 and 443 to Nginx if behind a router. Allow those ports and keep your existing SSH access. Keep PostgreSQL, port 8000 and any model server off the public internet.
- Install [Docker Engine and the Compose plugin](https://docs.docker.com/engine/install/) with support for `docker compose up --wait`. Use Engine 28 or newer for [loopback port isolation](https://docs.docker.com/engine/network/port-publishing/).
- Check for other public listeners with `sudo ss -lntp`. Keep Docker's ports 8000 and 60209 on loopback.

## 2. Start Reader

Follow the [Docker setup in README.md](README.md#docker) to start the three services and create your account. Check the upstream on the Nginx host before enabling HTTPS.

```sh
docker compose ps
curl -fsS -o /dev/null http://127.0.0.1:8000/login
```

Use `127.0.0.1:8000` for the upstream below. If you changed `READER_PORT`, update the port in each `proxy_pass` and the local check. Compose sets the Docker gateway and [Uvicorn's trusted proxy address](https://uvicorn.dev/settings/) together.

## 3. Get a certificate without serving Reader over HTTP

```sh
sudo apt update
sudo apt install nginx certbot
sudo mkdir -p /var/www/letsencrypt
sudoedit /etc/nginx/sites-available/reader
```

Start with this server block. Keep it in place for [Certbot webroot renewals](https://eff-certbot.readthedocs.io/en/stable/using.html#webroot).

```nginx
server {
    listen 80;
    listen [::]:80;
    server_name reader.example.com;

    location ^~ /.well-known/acme-challenge/ {
        root /var/www/letsencrypt;
    }
    location / {
        return 301 https://reader.example.com$request_uri;
    }
}
```

```sh
sudo ln -s /etc/nginx/sites-available/reader /etc/nginx/sites-enabled/reader
sudo nginx -t && sudo systemctl reload nginx
sudo certbot certonly --webroot -w /var/www/letsencrypt -d reader.example.com \
  --deploy-hook "systemctl reload nginx"
```

## 4. Enable HTTPS

Append this block to the same file. Use the certificate paths printed by Certbot. The [proxy headers](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_set_header) let Reader check the form origin and set Secure cookies. Nginx overwrites incoming forwarding headers and [limits login requests](https://nginx.org/en/docs/http/ngx_http_limit_req_module.html) per client IP. The upload limit leaves room for a 32 MiB book plus form data.

```nginx
limit_req_zone $binary_remote_addr zone=reader_login:10m rate=10r/m;

server {
    listen 443 ssl;
    listen [::]:443 ssl;
    server_name reader.example.com;
    if ($host != reader.example.com) { return 444; }

    ssl_certificate /etc/letsencrypt/live/reader.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/reader.example.com/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    add_header X-Content-Type-Options nosniff always;
    add_header X-Frame-Options DENY always;
    add_header Referrer-Policy same-origin always;

    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_read_timeout 240s;

    location = /login {
        limit_req zone=reader_login burst=5 nodelay;
        limit_req_status 429;
        proxy_pass http://127.0.0.1:8000;
    }
    location = /personal/import {
        client_max_body_size 34m;
        proxy_pass http://127.0.0.1:8000;
    }
    location ~ ^/(docs|redoc|openapi\.json)(/|$) {
        return 404;
    }
    location / {
        proxy_pass http://127.0.0.1:8000;
    }
}
```

## 5. Verify and maintain

```sh
sudo nginx -t && sudo systemctl reload nginx
sudo systemctl enable --now certbot.timer
sudo certbot renew --dry-run
curl -I http://reader.example.com/login
curl -sS -o /dev/null -w '%{http_code}\n' https://reader.example.com/login
curl -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' https://reader.example.com/
curl -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' https://reader.example.com/books/1/chapters/1
curl -sS -o /dev/null -w '%{http_code}\n' -X POST https://reader.example.com/register
```

Expect HTTP to redirect to HTTPS with 301. The HTTPS login page should return 200. Both the home page and the chapter link should redirect to `/login?next=…` with 303. The signed-out POST should return 401.

Open the home page in a private browser window. Sign in, check that `reader_session` has Secure and HttpOnly in browser storage, then import a book. Sign out and reopen the book link to verify that the sign-in form appears. Verify from outside the host that ports 8000, 60209 and 5432 are unreachable.

For 502 errors, check `docker compose logs --tail 100 web postgres`. If login returns 403, confirm the domain, HTTPS forwarding and Docker gateway. Back up the database, content volume and secrets before updates. Store backups outside the checkout with restricted access.

```sh
docker compose exec -T postgres pg_dump -U reader -Fc reader > /path/to/backup/reader.dump
docker compose exec -T web tar -C /data -cf - . > /path/to/backup/content.tar
git pull --ff-only
docker compose up -d --build --wait
```
