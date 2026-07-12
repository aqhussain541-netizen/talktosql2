# Deploying QueryFloor / talktosql — Full Stack on Railway

The whole app runs on Railway as **4 pieces** in one project, all from this
single repo:

| Railway service | What it is                        | Config used                 |
|-----------------|-----------------------------------|-----------------------------|
| **backend**     | FastAPI API                       | `backend/railway.json` (Docker) |
| **frontend**    | React + Vite static site          | `railway.json` (Nixpacks + `serve`) |
| **Postgres**    | Managed DB (app's own metadata)   | Railway plugin              |
| **Redis**       | Shared rate-limiter store         | Railway plugin              |

> Postgres here is **not** your customer data — only QueryFloor's own users,
> connections, chat history and audit log. Customer databases are added later
> from the admin UI, per-connection.

---

## 0. Generate your secrets first

```bash
# JWT_SECRET_KEY
python -c "import secrets; print(secrets.token_hex(32))"

# ENCRYPTION_KEY (must be a real Fernet key)
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```
Also get your **GROQ_API_KEY** from https://console.groq.com/keys

---

## 1. Create the project + databases

1. Railway → **New Project** → **Deploy from GitHub repo** → pick this repo.
2. Add the databases: **New** → **Database** → **Add PostgreSQL**. Repeat for **Add Redis**.
   - These are named `Postgres` and `Redis` by default — remember the names,
     you reference them below.

## 2. Backend service

1. On the service Railway created from the repo, open **Settings**:
   - **Root Directory:** `backend`
   - Railway will detect `backend/railway.json` and build the **Dockerfile**.
2. Rename this service to **backend** (Settings → Service name) so the
   variable references below match.
3. **Variables** tab — add:

   | Variable         | Value                                             |
   |------------------|---------------------------------------------------|
   | `ENV`            | `production`                                       |
   | `DATABASE_URL`   | `${{Postgres.DATABASE_URL}}`                        |
   | `REDIS_URL`      | `${{Redis.REDIS_URL}}`                              |
   | `JWT_SECRET_KEY` | *(the token_hex value from step 0)*                |
   | `ENCRYPTION_KEY` | *(the Fernet key from step 0)*                     |
   | `GROQ_API_KEY`   | *(your Groq key)*                                  |
   | `GROQ_MODEL`     | `llama-3.3-70b-versatile`                           |
   | `FRONTEND_URLS`  | `https://${{frontend.RAILWAY_PUBLIC_DOMAIN}}`       |
   | `WEB_CONCURRENCY`| `2`                                                |

   > The app reads `DATABASE_URL` automatically (falls back to it when
   > `APP_DB_URL` is unset) and rewrites `postgres://` → `postgresql://` for
   > SQLAlchemy — so nothing else to wire up.

4. **Settings → Networking → Generate Domain** to give the backend a public URL.

## 3. Frontend service

1. **New** → **GitHub Repo** → same repo again (a second service).
2. **Settings**:
   - **Root Directory:** `/` (repo root — where `railway.json` lives)
   - Rename the service to **frontend**.
   - Railway reads `railway.json`: `npm install && npm run build`, then
     `serve -s dist -l $PORT`.
3. **Variables** — add:

   | Variable       | Value                                          |
   |----------------|------------------------------------------------|
   | `VITE_API_URL` | `https://${{backend.RAILWAY_PUBLIC_DOMAIN}}`   |

   > `VITE_API_URL` is compiled into the bundle at **build time**. If you
   > change it later, redeploy the frontend so it's recompiled.
4. **Settings → Networking → Generate Domain** for the frontend's public URL.

## 4. Deploy & bootstrap

1. Trigger a deploy on both services (Railway usually auto-deploys on save).
   - If the frontend previously failed with the `npm ci` **EBUSY** error:
     **Deployments → ⋯ → Clear build cache**, then redeploy. The config now
     uses `npm install`, so it won't recur.
2. Open the **frontend** URL and **sign up** — the first account on a fresh
   deployment automatically becomes the admin.
3. In the admin panel, add a customer database **Connection** and start querying.

---

## Cross-reference cheat sheet

Railway links services by name via `${{ServiceName.VAR}}`:
- Backend CORS → frontend:  `FRONTEND_URLS = https://${{frontend.RAILWAY_PUBLIC_DOMAIN}}`
- Frontend API → backend:   `VITE_API_URL  = https://${{backend.RAILWAY_PUBLIC_DOMAIN}}`
- Backend DB / cache:        `${{Postgres.DATABASE_URL}}` / `${{Redis.REDIS_URL}}`

If you named your services differently, adjust the names inside `${{ }}`.

## Gotchas

- **CORS error in browser** = `FRONTEND_URLS` on the backend doesn't exactly
  match the frontend origin (scheme + host, no trailing slash).
- **Port** — both services bind to Railway's injected `$PORT` automatically
  (backend Dockerfile CMD, frontend `serve -l $PORT`).
- **SSO (OIDC/SAML)** stays off unless you add the optional `OIDC_*` / `SAML_*`
  vars (see `.env.example`) to the backend, pointing redirect/ACS URLs at the
  backend's Railway domain.
