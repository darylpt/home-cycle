# HomeCycle deployment runbook (Host 1)

This document and the templates under `deploy/` are **local artifacts only**. No live host was provisioned, installed, or tested as part of creating them. Live installation, DNS, TLS certificates, secrets, service enablement, and production smoke evidence are **operator-only** actions requiring separate approval.

## Topology decision

- **Host 1 (app host):** standalone HomeCycle runs as the non-root system user `homecycle` under **Gunicorn** (1 worker) on loopback `127.0.0.1:8000`, with **Nginx** terminating TLS on 443 and serving collected static assets from `/opt/homecycle/staticfiles`. SQLite lives at `/var/lib/homecycle/homecycle.sqlite3`; encrypted backups live at `/var/backups/homecycle`. No Docker, PostgreSQL, or WhiteNoise is required now.
- **Host 2 (outbound-only bot host):** remains the bot migration trigger. HomeCycle does **not** open inbound integration routes, and no Household Assistant `R5` integration routes or credentials are implemented. Pantry Plan `R4` and the explicit integration approval gate remain open. Host 2 paid provisioning is a separate decision.
- **HTTPS is required:** the PWA service worker (`/service-worker.js`, scope `/`) and secure cookies/HSTS depend on HTTPS. Nginx handles TLS and forwards `X-Forwarded-Proto`; production Django settings trust that header only behind the local Nginx proxy.
- **No off-host backup sync unit yet:** local encrypted backups are on the same host. Off-host object storage/credentials are deferred to a separate decision; until then copy backups off-host by an operator process you approve.

## Files

| Path | Purpose |
| --- | --- |
| `deploy/gunicorn.conf.py` | Gunicorn config: loopback bind/1 worker, access log disabled, error log stderr rendered through `RedactingFormatter` so invitation tokens/encoded paths/tracebacks are redacted. |
| `deploy/systemd/homecycle.service` | Gunicorn app service as `homecycle` using `--config /opt/homecycle/deploy/gunicorn.conf.py`, sandboxed, read-only code/config, writable only `/var/lib/homecycle`; `TimeoutStopSec=35` for Gunicorn's 30s graceful timeout. |
| `deploy/systemd/homecycle-backup.service` + `.timer` | Root-sandboxed daily encrypted backup (`CAP_DAC_READ_SEARCH` only, no env file); writes only `/var/backups/homecycle`; persistent timer with randomized delay. |
| `deploy/systemd/homecycle-health.service` + `.timer` | Root-sandboxed read-only health check every 15 minutes (`CAP_DAC_READ_SEARCH` only, passes `--key-file`, HMAC verified; DB quick check, backup freshness/hash, disk free). |
| `deploy/config/homecycle.env.example` | Placeholder-only production environment file. |
| `deploy/nginx/homecycle.conf.example` | HTTP→HTTPS, ACME webroot, TLS, security headers/CSP, static alias, proxy, no access logs. |
| `deploy/journald/homecycle.conf.example` | Journald size/retention drop-in. |

Production settings live in `homecycle/settings_production.py` and fail closed at startup when required environment values are missing/invalid. The base `homecycle/settings.py` remains the development/test default.

## Permission matrix

| Path / object | Owner:Group | Mode | Notes |
| --- | --- | --- | --- |
| `/opt/homecycle` (release, `.venv`, `manage.py`, `static/`) | `root:root` | dirs `0755`, files `0644` (executables as needed) | Read-only to the service; no runtime writes. |
| `/opt/homecycle/staticfiles` | `root:root` | `0755` dirs / `0644` files | Written by `collectstatic` during deploy, then served read-only by Nginx. |
| `/var/lib/homecycle` | `homecycle:homecycle` | `0700` | Only writable application data directory; maintenance units read it via root sandbox + `CAP_DAC_READ_SEARCH`. |
| `/var/lib/homecycle/homecycle.sqlite3` | `homecycle:homecycle` | `0600` | Runtime SQLite DB plus any `-wal`/`-shm`/`-journal` sidecars stay private. |
| `/var/backups/homecycle` | `root:root` | `0700` | Encrypted backups + manifests owned `root:root` `0600`; app user `homecycle` cannot read them. |
| `/etc/homecycle` | `root:homecycle` | `0750` | App service can read, cannot modify. |
| `/etc/homecycle/homecycle.env` | `root:homecycle` | `0640` | Contains runtime configuration and `SECRET_KEY`; never commit; maintenance units do not load it. |
| `/etc/homecycle/backup.key` | `root:root` | `0400` | Required by root-sandboxed backup/restore/health only; app user cannot read; generate out of band, never commit. |
| `/etc/systemd/system/homecycle*.service`, `*.timer` | `root:root` | `0644` | Installed by operator. |
| `/etc/nginx/sites-available/homecycle.conf` (and enabled link) | `root:root` | `0644` | Installed by operator. |
| `/etc/systemd/journald.conf.d/homecycle.conf` | `root:root` | `0644` | Installed by operator. |

The app commands fail closed if the backup key/backup directory/manifest/backup files are group/world accessible. Backup/health systemd units run as `root` with only `CAP_DAC_READ_SEARCH`, no `EnvironmentFile` (no `SECRET_KEY` exposure), and no write access except backup's `/var/backups/homecycle`; the network-facing `homecycle` app user cannot read the backup key or backup directory. Maintenance lock files (`.backup.lock` in `/var/backups/homecycle` and `.homecycle-restore.lock` in the target DB directory) are created mode `0600` and must remain private.

## Install sequence (operator-only, not executed here)

1. **Create OS user and directories.**
   ```sh
   sudo useradd --system --home-dir /opt/homecycle --shell /usr/sbin/nologin homecycle
   sudo install -d -o root -g root -m 0755 /opt/homecycle
   sudo install -d -o homecycle -g homecycle -m 0700 /var/lib/homecycle
   sudo install -d -o root -g root -m 0700 /var/backups/homecycle
   sudo install -d -o root -g homecycle -m 0750 /etc/homecycle
   ```
2. **Install release code and runtime venv under `/opt/homecycle`.**
   ```sh
   # Copy the local main checkout (commit recorded in your change ticket) without .git/.venv/sqlite/tests artifacts as appropriate.
   sudo rsync -a --delete --exclude .git --exclude .venv --exclude '*.sqlite3' --exclude '*.sqlite3-*' --exclude '.env*' --exclude staticfiles --exclude playwright-report ./ /opt/homecycle/
   sudo python3 -m venv /opt/homecycle/.venv
   sudo /opt/homecycle/.venv/bin/python -m pip install --upgrade pip
   sudo /opt/homecycle/.venv/bin/python -m pip install -r /opt/homecycle/requirements.txt
   sudo chown -R root:root /opt/homecycle
   sudo chmod -R u=rwX,go=rX /opt/homecycle
   ```
   `/opt/homecycle/requirements.txt` is runtime-only (Django + Gunicorn). `requirements-dev.txt` adds Playwright for development/CI only.
3. **Create env file and secrets (placeholders replaced out of band).**
   ```sh
   sudo install -o root -g homecycle -m 0640 deploy/config/homecycle.env.example /etc/homecycle/homecycle.env
   # Edit /etc/homecycle/homecycle.env: set unique SECRET_KEY (>=50 chars), ALLOWED_HOSTS,
   # CSRF_TRUSTED_ORIGINS (https://...), DATABASE_PATH, HOUSEHOLD_TIMEZONE, STATIC_ROOT.
   sudo sh -c 'umask 077; openssl rand -hex 32 > /etc/homecycle/backup.key'
   sudo chown root:root /etc/homecycle/backup.key
   sudo chmod 0400 /etc/homecycle/backup.key
   ```
   Generate `SECRET_KEY` with `python3 -c 'import secrets; print(secrets.token_urlsafe(64))'` in a secure shell; do not reuse the dev key or the placeholder. `homecycle.settings_production` rejects missing/weak keys, wildcard hosts, non-HTTPS CSRF origins, relative/in-repo database paths, and invalid `LOG_LEVEL`.
4. **Collect static files as root and migrate as `homecycle`.**
   ```sh
   sudo bash -c 'set -a; . /etc/homecycle/homecycle.env; set +a; /opt/homecycle/.venv/bin/python /opt/homecycle/manage.py collectstatic --noinput'
   sudo -u homecycle bash -c 'umask 077; set -a; . /etc/homecycle/homecycle.env; set +a; /opt/homecycle/.venv/bin/python /opt/homecycle/manage.py migrate --noinput'
   ```
   The `umask 077` keeps the newly created SQLite database mode `0600`. Do not start the service before migrations complete; the unit intentionally has no ExecStartPre migration step.
5. **Install systemd units and timers.**
   ```sh
   sudo install -o root -g root -m 0644 deploy/systemd/homecycle.service /etc/systemd/system/
   sudo install -o root -g root -m 0644 deploy/systemd/homecycle-backup.service /etc/systemd/system/
   sudo install -o root -g root -m 0644 deploy/systemd/homecycle-backup.timer /etc/systemd/system/
   sudo install -o root -g root -m 0644 deploy/systemd/homecycle-health.service /etc/systemd/system/
   sudo install -o root -g root -m 0644 deploy/systemd/homecycle-health.timer /etc/systemd/system/
   sudo systemd-analyze verify /etc/systemd/system/homecycle.service /etc/systemd/system/homecycle-backup.service /etc/systemd/system/homecycle-backup.timer /etc/systemd/system/homecycle-health.service /etc/systemd/system/homecycle-health.timer
   sudo systemctl daemon-reload
   sudo systemctl enable --now homecycle.service homecycle-backup.timer homecycle-health.timer
   ```
6. **Install Nginx template and journald drop-in.**
   ```sh
   sudo install -d -o root -g root -m 0755 /var/www/acme
   sudo install -o root -g root -m 0644 deploy/nginx/homecycle.conf.example /etc/nginx/sites-available/homecycle.conf
   # Replace homecycle.example.invalid and certificate paths; then enable and test.
   sudo ln -s /etc/nginx/sites-available/homecycle.conf /etc/nginx/sites-enabled/homecycle.conf
   sudo nginx -t && sudo systemctl reload nginx
   sudo install -d -o root -g root -m 0755 /etc/systemd/journald.conf.d
   sudo install -o root -g root -m 0644 deploy/journald/homecycle.conf.example /etc/systemd/journald.conf.d/homecycle.conf
   sudo systemctl restart systemd-journald
   ```
   Obtain TLS certificates through your approved ACME/DNS process before enabling the 443 server; keep certificate keys root-only. The template disables Nginx access logs (invitation tokens appear in `/invitations/<token>/` paths) and Gunicorn access logs (`--access-logfile /dev/null`). Django logs are filtered/rendered through redaction that also covers URL-encoded paths and tracebacks; do not enable token-bearing access logs on the reverse proxy. **Nginx `error_log` may still contain request URIs on upstream errors**, so keep it restricted (root-readable), rotated, and out of shared log aggregation. The port-80 redirect uses the canonical `$server_name` and also disables access logging/tokens. Nginx hides duplicate upstream security-header copies so HSTS, nosniff, frame, referrer, and service-worker cache headers are emitted once.

## Backup, restore, and health drills

Use isolated temp paths for drills unless performing a live operator restore.

**Manual backup (run as root with base settings, not the app env file):**
```sh
sudo env DJANGO_SETTINGS_MODULE=homecycle.settings DATABASE_PATH=/var/lib/homecycle/homecycle.sqlite3 /opt/homecycle/.venv/bin/python /opt/homecycle/manage.py homecycle_backup --database /var/lib/homecycle/homecycle.sqlite3 --backup-dir /var/backups/homecycle --key-file /etc/homecycle/backup.key
```
Run backup/health/restore as root (`sudo env ...`) rather than `sudo -u homecycle`, because the key and backups are root-only and root needs `CAP_DAC_READ_SEARCH` to read the app-owned DB in the sandboxed units. Never load `/etc/homecycle/homecycle.env` into maintenance commands/units.
- Uses the SQLite online backup API with chunked pages (never copies the live DB file), read-only source with `timeout=20`/`PRAGMA query_only=ON`, verifies `integrity_check` + `foreign_key_check`, records `user_version`, schema SHA-256, and migration count.
- Encrypts with OpenSSL AES-256-CBC using `-pbkdf2 -iter 200000 -salt` with key material passed via stdin (never `-K`/`-iv` on argv), a per-backup salt from OpenSSL's `Salted__` header, and a separate Python-derived HMAC-SHA256 key over `HOMECYCLE_BACKUP_ENVELOPE_V2` + salt + ciphertext in a v2 manifest/envelope (v1 rejected); writes `0600` files/manifests with no-clobber naming and prunes to 14 recent backups within a 28-day ceiling (always keeping at least 1).
- Create/prune are serialized by a private `0600` `.backup.lock` in `/var/backups/homecycle`; orphan managed `homecycle-*.backup` files not referenced by any manifest are removed fail-closed (symlink/insecure orphans error) while keeping the newest file if no manifests remain. If post-commit pruning fails, the command exits with an error after the newly committed backup/manifest remain in place for inspection/retry.
- File validation uses `lstat` symlink/permission checks before open; protection against a local root attacker racing replace/read between check and open (`O_NOFOLLOW`/fd-based validation) is accepted as a local-root-private-directory risk.
- **SQLite journal mode must remain the default Django `DELETE` mode (WAL disabled)** while `/var/lib/homecycle` is mounted `ReadOnlyPaths` in the backup/health units, because read-only SQLite connections cannot create WAL `-wal`/`-shm` sidecars. If you ever enable WAL, update the unit paths and re-test backups/health first.

**Restore drill (stop the service before any real restore; default refuses existing DB/sidecars without `--force`):**
```sh
sudo systemctl stop homecycle.service
sudo env DJANGO_SETTINGS_MODULE=homecycle.settings DATABASE_PATH=/var/lib/homecycle/homecycle.sqlite3 /opt/homecycle/.venv/bin/python /opt/homecycle/manage.py homecycle_restore --backup-file /var/backups/homecycle/<file>.backup --manifest /var/backups/homecycle/<file>.manifest.json --key-file /etc/homecycle/backup.key --database /var/lib/homecycle/homecycle.sqlite3 --owner homecycle --group homecycle --force
sudo systemctl start homecycle.service
```
- Verifies manifest/envelope/hash/HMAC/decryption/plaintext SHA-256/SQLite integrity/foreign keys/schema metadata before touching the target, serializes with a private `0600` `.homecycle-restore.lock` in the target directory, re-checks target/sidecars immediately before the swap, and uses a private temp dir inside the target directory with directory fsync after atomic replacement.
- Moves existing DB and `-wal`/`-shm`/`-journal` sidecars aside as private `.replaced-<timestamp>` files; writes the restored DB `0600`; applies `--owner`/`--group` (numeric ids are bounds-checked; defaults preserve an existing target's owner/group or current user for a fresh target, so production passes `homecycle:homecycle` explicitly); rolls back moved files if the final verification fails.
- Decrypted restore temp files live only in a private `.homecycle-restore-*` directory/`.restore-*` file inside the target parent and are explicitly unlinked after success/failure. If cleanup fails, the command logs a warning with the leftover path; operators should inspect the target directory and remove any leftover private temp files/dirs after a failed restore.
- For a non-destructive drill, restore to a temp sibling path (for example `/tmp/homecycle-restore-drill/homecycle.sqlite3`) and verify, then remove the temp directory.

**Health check:**
```sh
sudo env DJANGO_SETTINGS_MODULE=homecycle.settings DATABASE_PATH=/var/lib/homecycle/homecycle.sqlite3 /opt/homecycle/.venv/bin/python /opt/homecycle/manage.py homecycle_health --database /var/lib/homecycle/homecycle.sqlite3 --backup-dir /var/backups/homecycle --key-file /etc/homecycle/backup.key
```
- Read-only (`mode=ro`, `timeout=20`, `PRAGMA query_only=ON`): `PRAGMA quick_check`/SELECT, backup freshness <=26h, latest manifest chosen by parsed `created_at` (symlink manifests/backups rejected), latest envelope/ciphertext/hash verification, disk free threshold (default 512 MiB). The deployed health unit passes `--key-file /etc/homecycle/backup.key` and verifies HMAC (`hmac_verified: true`); the optional flag remains available for manual checks without key access and reports `hmac_verified: false` when omitted.
- Prune/backup maintenance fails closed on malformed/symlink/insecure manifests or backup files (including 0644 backups), and never deletes a backup file still referenced by any kept manifest.
- Exits `0` ok, `2` degraded (stale/missing backup or low disk), `1` error (DB failure or backup integrity failure); outputs JSON with no secrets.

## Production smoke checks (after operator cutover only)

- `curl -I http://homecycle.example.invalid/` returns 301 to `https://...`.
- `curl -I https://homecycle.example.invalid/` returns HTTPS redirect to login/schedule as appropriate, `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin`, and the CSP header.
- `/service-worker.js` is 200 with `Cache-Control: no-cache`; `/static/households/app.css`, `app.js`, `manifest.json`, and icons are 200 from `/opt/homecycle/staticfiles/`.
- Browser/PWA flow: sign up, sign in, invite + accept, create task, log completion, correct/undo, archive/restore, calendar filters/next dates/jump, offline page + retry; verify service worker scope `/`.
- `sudo journalctl -u homecycle.service` shows no invitation tokens or request bodies; confirm Nginx access log is off.
- Run manual backup + health check and verify new manifest/backup files are `0600` under `/var/backups/homecycle` (root-owned), `homecycle-health.service` reports `hmac_verified: true`, and the `homecycle` app user cannot read `/etc/homecycle/backup.key` or `/var/backups/homecycle`.
- Confirm `collectstatic` manifest/static assets exist and Django `check --deploy` was run before cutover.

## Rollback

- Application rollback: restore the previous `/opt/homecycle` release (root-owned), reinstall/collectstatic if static assets changed, then `sudo systemctl restart homecycle.service` and repeat smoke checks.
- Data rollback: `sudo systemctl stop homecycle.service`; restore the pre-change `.replaced-<timestamp>` DB/sidecars or an approved encrypted backup using `homecycle_restore --force`; verify `homecycle_health`; start service. Keep the moved-aside backup files until verification is complete.

## Operator-only live cutover checklist (NOT executed)

- [ ] Separate approval/change ticket for live Host 1 cutover and HTTPS DNS/TLS ownership.
- [ ] Confirm Host 1 capacity, firewall rules (public 80/443 only; Gunicorn stays loopback), and Host 2 boundary (outbound-only bot host; no HomeCycle integration routes enabled).
- [ ] Provision OS user/directories per permission matrix; verify `/opt/homecycle`/`/etc/homecycle` are read-only to `homecycle` and DB/backup dirs are `0700`/`0600`.
- [ ] Install release + runtime venv from the approved commit; record commit SHA.
- [ ] Generate and install unique `SECRET_KEY`, root-only `backup.key` (`root:root 0400`), domain values, and real certificate paths out of band; never commit them. Verify root-sandboxed backup/health units have only `CAP_DAC_READ_SEARCH`, no env file, and root-owned `/var/backups/homecycle` `0700`.
- [ ] Run `check --deploy`, `migrate --noinput`, `collectstatic --noinput` with production env; verify static assets and service worker URL/scope.
- [ ] Install/enable hardened systemd units and timers; verify `systemd-analyze verify`, timer schedule, and journald retention.
- [ ] Run `nginx -t` and reload; verify HTTPS redirect, HSTS, CSP/security headers, no access-log token leakage.
- [ ] Run backup, restore-to-temp drill (`--owner homecycle --group homecycle`), and health check with `--key-file`; inspect JSON status/exit codes (`hmac_verified: true`), ownership, and file permissions.
- [ ] Complete browser smoke journey (signup/login/invite/task/completion/archive/calendar/offline) and record evidence.
- [ ] Decide and separately implement off-host backup sync (bucket/credentials deferred); do not claim off-host durability until then.
- [ ] Do not implement HomeCycle/HA `R5` integration or provision Host 2 paid bot hosting under this deployment; those gates remain open and separate.
