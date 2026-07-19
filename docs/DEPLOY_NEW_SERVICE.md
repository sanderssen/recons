# Deploy a New Service on the Hostinger VPS

One-page reference for hosting any new service on the existing Coolify-managed VPS. Assumes the box is built per `REFORMAT_GUIDE.md` (Coolify installed, Traefik handling ports 80/443, firewall + swap configured).

---

## The box

| Field | Value |
|---|---|
| Hostname | `srv961023.hstgr.cloud` |
| Public IP | `72.60.89.127` |
| OS | Ubuntu 24.04 LTS |
| Orchestrator | Coolify v4 (web UI at `https://coolify.slantdata.co.za`) |
| TLS | Let's Encrypt, auto-provisioned by Coolify Traefik |
| Domain at GoDaddy | `slantdata.co.za` (most services); `slantresearch.com` is separate (WordPress) |
| Open ports | 22 (SSH), 80 (HTTP→HTTPS redirect), 443 (HTTPS), 8000 (Coolify dashboard) |
| Out-of-Coolify | SENS scraper (`/opt/sens/new_sens_repo`, standalone docker compose, no HTTP) |

---

## The deploy pattern (every service does these six steps)

### 1. Make the repo deployable
- Single `Dockerfile` at repo root.
- App runs in the foreground (no `nohup`, no systemd).
- One port exposed via `EXPOSE`. Match it to `CMD`'s bind.
- `HEALTHCHECK` in the Dockerfile + a `GET /healthz` (or `/health`) returning `200`.
- Stdout/stderr = your logs (Coolify captures both).

### 2. DNS at GoDaddy
Add an **A record**:
- Name: `<service>` (e.g. `webanalytics`, `n8n`, `coolify`)
- Value: `72.60.89.127`
- TTL: 600s while testing, 3600s once stable.

Verify from your Mac: `dig +short <service>.slantdata.co.za` → `72.60.89.127`.

### 3. Coolify Sources (one-time per repo, not per service)
Left sidebar → **Sources** → **+ Add** → **GitHub App** → authorise → "Only select repositories" → pick the repo.
Reusable across every future app. Don't re-add.

### 4. Create the application
Inside a Project → **+ New Resource** → **Application**:
- Source: the GitHub App you connected.
- Build Pack: **Dockerfile** (auto-detected).
- **Ports Exposes:** match your `EXPOSE` value exactly.
- **Domains:** `https://<service>.slantdata.co.za` — no trailing slash, no trailing backtick, leading `https://` is required.
- **Direction:** "Allow www & non-www" is the safe default.

### 5. Environment variables
**Environment Variables** tab → **+ Add** for each.
- Secrets (keys, tokens, signing secrets): click the **lock icon** to mask in UI + logs.
- Non-secrets (URLs, allowlists, flags): leave unlocked for easy visibility.
- Generate secrets locally: `python3 -c "import secrets; print(secrets.token_hex(32))"`.

### 6. Deploy
Click **Deploy**. Coolify pulls, builds, starts the container, then requests the Let's Encrypt cert (~30 s once DNS resolves).
Turn on **Auto deploy on push** in Webhooks so `git push origin main` re-deploys.

---

## Conventions used across all services

- **Ports:** pick one container-internal port. `8000` (Python/FastAPI) and `3000` (Node) are typical. Coolify + Traefik handles everything external.
- **Healthcheck:** `GET /healthz` returning `200 OK`, no auth required.
- **Logs:** stdout/stderr only. No log files inside the container.
- **Persistent storage:** if you need it, add a Coolify-managed volume in the application's **Persistent Storage** tab — never write to the container filesystem.
- **Secrets in git:** never. `.gitignore` should include `.env`, `.venv`, `__pycache__`.
- **Outbound email:** route through Resend (already verified for `slantdata.co.za`). Don't try to SMTP from the VPS directly — port 25 is blocked / IP has no reputation.

---

## Common gotchas (learned)

| Symptom | Cause |
|---|---|
| Can't find "Sources" in Coolify Settings | It's in the **left sidebar**, top-level. |
| Container Labels show wrong port after changing Ports Exposes | You forgot to click **Save** at the top of the General page — labels regenerate on save. |
| Let's Encrypt fails on first deploy | DNS hasn't propagated. Wait, then click **Re-issue Certificate** in the Domains panel. |
| Deploy succeeds but `/healthz` 404s | Healthcheck path in Coolify doesn't match what the app actually serves. Fix the path in the Healthcheck tab. |
| Auto-deploy doesn't fire on push | Webhook not enabled, or repo isn't in the GitHub App's selected list. |
| Env var change has no effect | Coolify requires a redeploy (not just a restart) for env-var changes. |
| Trailing backtick / stray whitespace in Domain field | Coolify silently accepts it and TLS issuance fails. Re-paste cleanly. |
| Adding a new inbound port | Don't. Route everything through Traefik on 443. If you really must, `ufw allow <port>/tcp` and document it here. |

---

## Verification (run from your Mac after every deploy)

```bash
dig +short <service>.slantdata.co.za                       # 72.60.89.127
curl -sI https://<service>.slantdata.co.za/healthz         # HTTP/2 200, valid cert
curl -s  -o /dev/null -w "%{http_code}\n" https://<service>.slantdata.co.za/
```

On the VPS itself when debugging:
```bash
docker ps                                                  # confirm container is Up
docker logs --tail 100 <container-name>                    # recent app output
ss -tlnp | grep -E ':(80|443) '                            # Traefik is bound
```

---

## Service inventory (keep this current)

| Service | Domain | Internal port | Repo | Notes |
|---|---|---|---|---|
| Coolify dashboard | `coolify.slantdata.co.za` | 8000 | n/a | The orchestrator itself |
| n8n | `n8n.<your-domain>` | 5678 | Coolify-managed image | Workflow automation |
| webanalytics | `webanalytics.slantdata.co.za` | 8000 | `github.com/<you>/webanalytics` | Magic-link gated viewer |
| SENS scraper | _(no HTTP)_ | n/a | `github.com/sanderssen/new_sens_repo` | Outside Coolify, standalone docker compose |
| Recon | `recon.slantdata.co.za` | 8000 | this repo | Budget recon; SQLite on a volume |
| _next service…_ | | | | |

---

## Recon-specific deploy notes

The generic checklist applies; the data-durability bits below are non-negotiable
because the whole value is 14 years of irreplaceable financial history.

1. **Persistent volume (critical).** Add a Coolify **Persistent Storage** mount at
   `/data` and set env `RECON_DATA_DIR=/data`. The SQLite DB, `memory.pkl` and
   backups all live there. Without this, a redeploy wipes everything.
2. **Env vars** (see README table; lock the secrets): `SESSION_SECRET`,
   `ALLOWED_EMAILS` (the 2 logins — *this also disables the dev login bypass*),
   `RESEND_API_KEY`, `EMAIL_FROM`, `BASE_URL=https://recon.slantdata.co.za`,
   `ANTHROPIC_API_KEY`.
3. **Seed the data once** (the parquet is gitignored, so the image ships empty):
   copy `transactions.parquet` onto the `/data` volume and run
   `python -m recon.web.seed` in the container (Coolify → Terminal, or a one-off
   command). This builds the DB + memory index from the spreadsheet history.
4. **Backups (Scheduled Task).** Add a Coolify **Scheduled Task**:
   `python -m recon.web.backup`, daily. It keeps the last 14 gzip snapshots on the
   volume and — if `BACKUP_EMAIL_TO` (Resend) or `BACKUP_RCLONE_REMOTE` (e.g.
   `b2:recon-backups`) is set — ships a copy off-box. Set at least one off-box
   target: Coolify volumes are **not** snapshotted.

---

## When you start a new service, copy this checklist

- [ ] Repo has a working Dockerfile + `/healthz` endpoint
- [ ] A record `<service>.slantdata.co.za` → `72.60.89.127` added at GoDaddy
- [ ] Coolify source for the repo is connected (or reuse existing)
- [ ] Coolify application created with correct Ports Exposes and Domain
- [ ] All env vars set, secrets locked
- [ ] Healthcheck path matches the app
- [ ] First deploy succeeds, TLS cert issued
- [ ] Auto-deploy on push enabled
- [ ] `dig` + `curl /healthz` verify from your Mac
- [ ] Service inventory table above updated
