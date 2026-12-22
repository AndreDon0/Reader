# Publish Reader with Docker and Nginx

This guide uses a Debian or Ubuntu server with Nginx on the host. Replace `reader.example.com` everywhere with your domain. Nginx handles HTTPS. Docker runs Reader and PostgreSQL on a dedicated network.

**Decide who can read the catalog before going live.** Registration is closed. Guests can still browse books and open chapters, which can trigger downloads. For a private site, enable the optional Nginx password gate below before loading the HTTPS configuration.

## 1. Prepare the host

- Point the DNS A record at the server. Add AAAA only if IPv6 works. Forward TCP 80 and 443 to Nginx if behind a router. Allow those ports and keep your existing SSH access. Keep PostgreSQL, port 8000 and any model server off the public internet.
- Install [Docker Engine and the Compose plugin](https://docs.docker.com/engine/install/) with support for `docker compose up --wait`. Use Engine 28 or newer for [loopback port isolation](https://docs.docker.com/engine/network/port-publishing/).
- Check out the repository and run the Compose commands from its root. Stop the old `reader_site.service` before switching over if it already listens on port 8000. Check for other public listeners with `sudo ss -lntp`.

**Moving an existing installation.** `compose.site.yaml` creates a separate project with empty named volumes. It leaves the original `compose.yaml` database under `/srv` untouched. To keep your accounts and catalog, follow the restore instructions in step 2 **before** starting the web service. Keep the old data and a tested backup until you have verified the move.

## 2. Start Reader

Create secrets once. Run in a shell without exported database or Reader settings, since shell variables override the file. The command refuses to overwrite an existing file.

```sh
(umask 077; set -eC
  {
    printf 'POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 32)"
    printf 'DATABASE_PASSWORD=%s\n' "$(openssl rand -hex 32)"
    printf 'READER_SESSION_SECRET=%s\n' "$(openssl rand -hex 48)"
  } > .env.site
)
```

Keep a secure copy of `.env.site`. PostgreSQL initializes its passwords only on the first start. The web service uses the separate `reader` role. Changing the session secret signs everyone out. Optionally add `READER_LLM_BASE_URL` and `READER_LLM_MODEL` using an address reachable from the container. Source downloads use direct connections in this image, which does not include Xray.

If `172.30.193.0/24` overlaps another network, set `READER_NETWORK_PREFIX` to an unused private prefix such as `172.29.194`. Compose sets the gateway and [Uvicorn's trusted proxy address](https://uvicorn.dev/settings/) together. Keep the web port bound to loopback.

Define this helper again in each new shell.

```sh
reader_compose() {
  docker compose --env-file .env.site -f compose.site.yaml "$@"
}
reader_compose config --quiet
reader_compose build web
reader_compose up -d --wait postgres
```

**Optional restore for an existing Reader server.** Stop writes on the old site and updater. Make a PostgreSQL custom-format dump with `pg_dump -Fc`. On the new server, restore it into the empty database before the first web start. Replace the three paths below. Copy the contents of the old chapter and cover directories with their relative paths intact.

```sh
reader_compose exec -T postgres pg_restore -U reader -d reader --no-owner --no-acl --exit-on-error < /path/to/reader.dump
reader_compose run --rm --no-deps web mkdir -p /data/files /data/covers
tar -C /path/to/old/files -cf - . | reader_compose run --rm -T --no-deps web tar -C /data/files -xf -
tar -C /path/to/old/covers -cf - . | reader_compose run --rm -T --no-deps web tar -C /data/covers -xf -
```

Start the site. Reader runs Alembic before accepting requests. Only the web service publishes a host port.

```sh
reader_compose up -d --wait
reader_compose ps
reader_compose exec web alembic current
curl -fsS -o /dev/null http://127.0.0.1:8000/
```

On an empty database, create your first account. Repeat for each person you invite. The command prompts for the password twice. Existing accounts can sign in as usual.

```sh
reader_compose exec web python create_user.py andrey
```

The catalog starts empty on a fresh install. To enable release polling, run `reader_compose --profile updates up -d --build --wait` and use the same profile when updating. Run only one updater for this database. For a full catalog import, see [Catalog downloads](README.md#catalog-downloads).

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

    # Optional private site gate
    # auth_basic "Reader";
    # auth_basic_user_file /etc/nginx/reader.htpasswd;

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

**Optional private site gate.** Uncomment both `auth_basic` lines above and create a separate Nginx password. Everyone must pass this gate before reaching Reader. Use `-c` only for the first entry because it replaces the file.

```sh
sudo apt install apache2-utils
sudo htpasswd -cB /etc/nginx/reader.htpasswd andrey
sudo chown root:www-data /etc/nginx/reader.htpasswd
sudo chmod 640 /etc/nginx/reader.htpasswd
```

## 5. Verify and maintain

```sh
sudo nginx -t && sudo systemctl reload nginx
sudo systemctl enable --now certbot.timer
sudo certbot renew --dry-run
curl -I http://reader.example.com/login
curl -sS -o /dev/null -w '%{http_code}\n' https://reader.example.com/login
curl -sS -o /dev/null -w '%{http_code}\n' https://reader.example.com/register
curl -sS -o /dev/null -w '%{http_code}\n' -X POST https://reader.example.com/register
```

Expect a 301 redirect, then 200, 404 and 405 or 404. With the private gate enabled, HTTPS requests return 401 until you add `-u andrey` to curl. Sign in over HTTPS, check that `reader_session` has Secure and HttpOnly in browser storage, then import a book. Verify from outside the host that ports 8000 and 5432 are unreachable.

For 502 errors, check `reader_compose logs --tail 100 web postgres`. If login returns 403, confirm the domain, HTTPS forwarding and Docker gateway. Back up the database, content volume and secrets before updates. Store backups outside the checkout with restricted access.

```sh
reader_compose exec -T postgres pg_dump -U reader -Fc reader > /path/to/backup/reader.dump
reader_compose exec -T web tar -C /data -cf - . > /path/to/backup/content.tar
git pull --ff-only
reader_compose up -d --build --wait
```

Use `reader_compose --profile updates down` to stop the stack including any updater. Adding `-v` deletes the database and content volumes.
