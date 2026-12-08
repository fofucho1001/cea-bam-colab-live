# EOSC Data Portal

This project runs a PostgreSQL database and a Streamlit web app with Docker Compose. It is meant for a
virtual machine on the European Open Science Cloud (EOSC).

| URL | Who can use it | What it does |
|---|---|---|
| `https://<domain>/` | Anyone, no login | Browse, filter, plot and download every table and view, and run custom functions (`app/lib/custom_functions.py`) |
| `https://<domain>/write` | Admins only (login required) | Add rows by typing them in, uploading CSV/Excel/JSON, or running Python scripts. Every write is recorded in an audit log |

```
Internet ─443─▶ proxy (Caddy: automatic HTTPS) ─▶ app (Streamlit) ─▶ db (PostgreSQL 16)
                 the only published ports              frontend net        internal net only
```

## Repository layout

```
docker-compose.yml        4 services: db, app, api, proxy
.env.example              all configuration (copy to .env)
db/init/01-schema.sql     ← YOUR SCHEMA FILE (example included)
db/init/02-roles.sh       least-privilege roles + audit.write_log
db/init/03-views.sql      read-only views (cv_data: CV points + sample/measurement info)
db/init/90-sample-data.sql  demo rows – delete for production
proxy/Caddyfile           HTTPS + security headers
app/streamlit_app.py      routing: / → read, /write → write
app/views/read.py         public page
app/views/write.py        admin page
app/lib/                  db access, validation/ingest, auth
app/scripts/ingest.py     CLI bulk loader for any table
app/scripts/ingest_cv.py  CLI loader for two-column (V, A) CV files (run on the VM)
app/api/main.py           HTTPS API for data-loading scripts (served at /api/)
client/portal_client.py   script/library to load data from your own computer
```

## Using your own schema

Replace `db/init/01-schema.sql` with your schema. The app reads the table structure from the database
when it runs, so both pages adapt to your tables without any code changes:

* Tables and views show up on the read page. Views are a good way to give readers a joined, easy-to-read dataset.
* The write page shows tables only. It marks columns as required when they are `NOT NULL` and have no default.
  Foreign-key columns become dropdowns.
* Text from `COMMENT ON TABLE/COLUMN` is shown as help text.

> The scripts in `db/init` run **only on first start, when the data volume is empty**. To change the
> schema after that, either reset the database (`docker compose down -v`, which **deletes all data**) or apply
> SQL migrations as the owner, for example:
> `docker compose exec -T db psql -U portal_owner portal < migration.sql`.
> New tables automatically get the right grants (`ALTER DEFAULT PRIVILEGES`).
> For a long-lived project, consider a migration tool such as Alembic, Sqitch or Flyway.

## Deploying on an EOSC VM

1. Create a VM (Ubuntu 22.04/24.04, at least 2 vCPU and 4 GB RAM) and install Docker Engine with the Compose plugin.
2. Open ports **80 and 443** in the VM's security group. Keep 5432 closed.
3. Point a DNS name at the VM's public IP. Many EOSC/EGI clouds provide one, for example through the EGI Dynamic DNS service.
4. Copy the project to the VM, then create and edit the configuration:
   ```bash
   cp .env.example .env
   ```
   Set `DOMAIN` and `PUBLIC_URL`, generate the passwords (`openssl rand -base64 32`) and fill in the auth settings.
5. Start the stack:
   ```bash
   docker compose up -d --build
   ```
   Caddy gets the TLS certificate from Let's Encrypt automatically.

For a local test, set `DOMAIN=localhost`. Caddy then serves a self-signed certificate.

## Write-page authentication

**Recommendation: OpenID Connect through EGI Check-in, the EOSC AAI proxy** (`AUTH_MODE=oidc`).

* Admins log in with their home-institution account (eduGAIN), ORCID, or a social login. You store no passwords.
* It uses Streamlit's built-in `st.login`, so there is no extra container to run.
* Access is controlled by `ADMIN_EMAILS` and/or `ADMIN_ENTITLEMENTS`. Entitlements let you grant access by
  membership of a Virtual Organisation or group, which is managed in Check-in rather than in this app.
* Setup: register an OIDC client at the EGI Federation Registry. Start with the *demo* instance for testing.
  Use the redirect URI `https://<domain>/oauth2callback`. Then put the client ID and secret in `.env`.
  The same configuration works with any OIDC provider, such as an institutional Keycloak or Google, by changing `OIDC_METADATA_URL`.

**Fallback: local accounts** (`AUTH_MODE=password`). Use this until the OIDC client is approved.

* Create a hash with `docker compose run --rm app python -m lib.hashpw` and put it in `ADMIN_USERS`.
* Limitation: the login lasts only for the browser tab's session.

Other options considered:
* oauth2-proxy in front of `/write`: stronger isolation, but one more service to run.
* HTTP basic auth in Caddy: simple, but cannot handle per-user audit or logout well.

## Security and good practice built in

* **Database roles:** each part of the system uses only the access it needs.
  * The public page connects as `app_reader`: SELECT only, read-only transactions, 30 s statement timeout,
    and a row cap (`READ_ROW_LIMIT`).
  * The write page and scripts connect as `app_writer`: SELECT/INSERT/UPDATE, no DDL, no DELETE.
  * The owner/superuser is never used by the app.
* **Network:** the database is on an `internal` Docker network and is unreachable from the internet. Only
  Caddy publishes ports, and it serves HTTPS only, with HSTS. Scripts load data through the `/api/` routes.
* **Writes:**
  * Every insert runs in a single transaction: either all rows go in or none do.
  * Rows are validated before insert: unknown columns are rejected and required columns must be filled.
  * You can choose to skip duplicates instead of failing.
  * Every write is logged to `audit.write_log` with who, when, how and how many. The public reader cannot see this schema.
* **Secrets:** they live only in `.env`, which is git-ignored, and are written into `secrets.toml` when the
  container starts. They are never baked into the image.
* **Containers:** the app runs as a non-root user and has health checks. Dependency versions are pinned.

## Adding data from Python

On the VM (recommended):

```bash
docker compose cp data.csv app:/tmp/data.csv
```

```bash
docker compose exec app python scripts/ingest.py measurements /tmp/data.csv --on-conflict skip --actor alice
```

**CV data goes in two steps**, because `cv_points.data_file_id` is a foreign key to
`measurements.data_file_id`:

1. Create the measurement. Leave `data_file_id` empty; the database assigns it. (Typing your own number
   does not advance the database's counter and can make a later insert fail as a duplicate.)
2. Upload the two-column file (potential in V, current in A, in the order measured) to that `data_file_id`.
   `point_index` is filled in automatically:

```bash
docker compose cp run1.csv app:/tmp/run1.csv
```

```bash
docker compose exec app python scripts/ingest_cv.py 3 /tmp/run1.csv --actor alice
```

From your own code, use `lib.ingest.insert_dataframe(make_engine("writer"), "table", df, actor=..., method="script")`.

### From your own computer (HTTPS API)

The database stays closed. A small `api` service answers at `https://<domain>/api/`, applies the **same
administrator check as the write page** (`AUTH_MODE`), and writes through the same validated, all-or-nothing,
audited code. `client/portal_client.py` needs only Python's standard library:

```bash
export PORTAL_URL=https://<domain>  PORTAL_USER=alice    # the password is asked for
python client/portal_client.py table measurements measurements.csv   # prints the new IDs
python client/portal_client.py cv 3 run1.csv                         # (V, A) file of data_file_id 3
```

```python
from portal_client import Portal
portal = Portal("https://<domain>", user="alice", password="...")
r = portal.insert_rows("measurements", df)                   # DataFrame, list of dicts or CSV/JSON path
print(r["ids"])                                              # [{"measurement_id": 3, "data_file_id": 3}]
portal.upload_cv_file("run1.csv", r["ids"][0]["data_file_id"])
```

* **Password mode:** the API accepts the same usernames and passwords as `ADMIN_USERS`.
* **OIDC mode:** send an access token from your provider (`PORTAL_TOKEN`). The API verifies it at the provider
  and applies `ADMIN_EMAILS` / `ADMIN_ENTITLEMENTS`; rights are re-checked at least once a minute.
* **Protection:** HTTPS only (the client refuses plain `http://` except for localhost), 5 failed logins per
  address and 15 minutes, uploads limited to `API_MAX_MB` (default 50), and every call is logged with method `api`.
* **Endpoints:** `POST /api/cv-files?data_file_id=3&filename=run1.csv` (file as body),
  `POST /api/tables/<table>?on_conflict=skip` (CSV or JSON list as body; answers with the new IDs),
  `GET /api/health`.

## Operations

Back up the database:

```bash
docker compose exec -T db pg_dump -U portal_owner -Fc portal > backup_$(date +%F).dump
```

Restore a backup:

```bash
docker compose exec -T db pg_restore -U portal_owner -d portal --clean < backup.dump
```

Follow the app logs:

```bash
docker compose logs -f app
```

Update the images and rebuild:

```bash
docker compose pull && docker compose up -d --build
```

Schedule the backup with cron and copy the files off the VM, for example to EOSC/EGI object storage.
