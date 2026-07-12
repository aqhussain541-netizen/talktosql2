# Deploying QueryFloor / talktosql on Render

This repo ships a Render **Blueprint** (`render.yaml`) that provisions the
entire stack automatically:

| Render service       | What it is                                   |
|----------------------|----------------------------------------------|
| `talktosql-backend`  | FastAPI API (built from `backend/Dockerfile`)|
| `talktosql-frontend` | React + Vite static site                     |
| `talktosql-db`       | Managed Postgres — the app's own metadata DB |
| `talktosql-redis`    | Key Value (Redis) for shared rate limiting   |

> The Postgres DB is **not** your customer data. It only stores QueryFloor's
> own users, connections, chat history and audit log. Customer databases are
> added later, per-connection, from the admin UI.

---

## 1. Generate your two secrets

Render auto-generates `JWT_SECRET_KEY`, but you must supply these two:

```bash
# ENCRYPTION_KEY (Fernet — must be a real Fernet key)
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

# GROQ_API_KEY — get it from https://console.groq.com/keys
```

## 2. Create the Blueprint on Render

1. Push your branch (this file + `render.yaml`) to GitHub.
2. Render Dashboard → **New +** → **Blueprint**.
3. Select this repository and branch.
4. Render reads `render.yaml` and shows every `sync: false` variable to fill in.

## 3. Fill in the environment variables

Render URLs follow the pattern `https://<service-name>.onrender.com`. As long
as the service names in `render.yaml` are available for your account, they are:

- **Backend:** `https://talktosql-backend.onrender.com`
- **Frontend:** `https://talktosql-frontend.onrender.com`

> If Render appends a random suffix (because a name was taken globally), use
> the actual URLs it shows you instead of the ones above.

Set the variables:

**On `talktosql-backend`:**
| Variable         | Value                                             |
|------------------|---------------------------------------------------|
| `ENCRYPTION_KEY` | the Fernet key from step 1                         |
| `GROQ_API_KEY`   | your Groq key                                      |
| `FRONTEND_URLS`  | `https://talktosql-frontend.onrender.com` (no trailing slash) |

**On `talktosql-frontend`:**
| Variable       | Value                                       |
|----------------|---------------------------------------------|
| `VITE_API_URL` | `https://talktosql-backend.onrender.com`    |

> `VITE_API_URL` is baked into the frontend **at build time**. If you change it
> later, trigger a **Manual Deploy → Clear build cache & deploy** on the
> frontend so the new value is compiled in.

## 4. Deploy & bootstrap the first admin

1. Apply the blueprint. First build takes a few minutes (the backend image
   compiles SAML/xmlsec deps).
2. Open the frontend URL and **sign up**. The very first account on a fresh
   deployment automatically becomes the admin (see the signup bootstrap rule
   in `CLAUDE.md` §6).
3. In the admin panel, add a customer database **Connection** and start asking
   questions.

---

## Notes & gotchas

- **Free plan sleeps.** Free web services spin down after inactivity; the first
  request after idle is slow. Free Postgres is deleted after ~30 days — upgrade
  to a paid plan for anything real.
- **Port binding.** The backend now binds to Render's injected `$PORT`
  (`Dockerfile` CMD falls back to `8000` locally, so `docker-compose` is
  unaffected).
- **CORS errors** in the browser almost always mean `FRONTEND_URLS` on the
  backend doesn't exactly match the frontend origin (scheme + host, no slash).
- **SSO (OIDC/SAML)** stays disabled unless you add the optional `OIDC_*` /
  `SAML_*` vars from `.env.example` to the backend service. Point their
  redirect/ACS URLs at the backend's Render URL.
- **Redis** enables safe multi-worker operation, which is why `WEB_CONCURRENCY`
  is set to `2` in the blueprint.
