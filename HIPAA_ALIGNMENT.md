# HIPAA Security Posture — Engineering-Side Mapping

**This document is NOT a HIPAA compliance certification, a legal opinion, or a
substitute for a formal risk assessment.** It's an honest, engineering-level
mapping of what QueryFloor's code currently does against HIPAA's *Security
Rule* technical safeguards (45 CFR § 164.312), written so you (or whoever's
selling this to a covered entity) knows exactly what's actually true versus
what still needs organizational/legal work. **Do not hand this to a customer
as proof of compliance.** Real HIPAA compliance requires: a formal risk
assessment, signed Business Associate Agreements (BAAs) with every
subcontractor that touches PHI, documented policies and workforce training,
and — for anything customer-facing — a third-party security review. None of
those are things code can produce; they need a compliance professional or
lawyer.

---

## 1. The one finding that matters most: third-party LLM calls

**QueryFloor sends live query data to Groq's API.** Specifically:

- `app/sql_generator.py`'s `generate_sql()` sends the user's **question text**
  and the **schema context** (table/column names, business glossary terms,
  relationship descriptions) to Groq to generate SQL.
- `summarize_result()` sends the **actual result rows** — i.e. real data
  pulled from the customer's database — to Groq to produce the plain-language
  summary.

If a customer's database contains PHI (patient names, diagnoses, claim
details — exactly the kind of data this product's insurance/healthcare target
market has), **that PHI is being transmitted to a third-party AI provider on
every single query.** Under HIPAA, that makes Groq a "business associate," and
a covered entity legally cannot send them PHI without a signed BAA in place
first.

**This is not a bug to fix in code** — it's a business/legal decision:
- Check whether Groq offers a BAA-eligible enterprise tier (as of this
  writing, standard Groq API access does not; verify current status directly
  with Groq before relying on this).
- If not, the deployment either needs a different LLM provider that does offer
  a BAA (e.g. certain enterprise plans of OpenAI/Azure OpenAI/AWS Bedrock/
  Anthropic all offer HIPAA-eligible tiers with a signed BAA), or the customer
  needs to only connect databases that contain de-identified/non-PHI data.
- This is the single highest-priority item to resolve before selling into a
  covered entity that will put real PHI behind this tool.

---

## 2. Technical safeguards (45 CFR § 164.312) — what's actually there today

| Safeguard | Requirement | Current implementation |
|---|---|---|
| Access control — unique user identification | Every user has a unique identifier | Every account is a unique `email`; JWT `sub` claim is the user's DB id |
| Access control — emergency access procedure | A way to get at ePHI in an emergency | Not implemented — would be an admin/break-glass account provisioning process, organizational not code |
| Access control — automatic logoff | Sessions end after inactivity | JWTs expire after `JWT_EXPIRE_MINUTES` (24h default, configurable); frontend auto-logs-out on any 401 (see `api.js`'s `auth:expired` handling). No inactivity-based shorter timeout yet — only absolute token expiry |
| Access control — encryption/decryption | ePHI protected via encryption | Passwords: bcrypt. Customer DB credentials: Fernet, encrypted at rest, decrypted only in-memory. API keys: SHA-256 hashed, plaintext never stored. **ePHI itself, in the customer's own database, is NOT encrypted by this app** — that's the customer's database's own encryption-at-rest responsibility (e.g. RDS/Cloud SQL encryption), outside this codebase |
| Audit controls | Record and examine activity in systems with ePHI | Every request logged (JSON) with caller identity, timestamp, method/path/status/IP (`main.py`'s `log_requests`). Every query is logged to `QueryLog` (question, generated SQL, status, row count, timestamp) — visible via `/audit-log`. **Gap**: logs are local JSON to stdout; no centralized/tamper-evident log storage is wired up yet (add a log shipper — e.g. to CloudWatch/Loki/Datadog — and consider log retention/immutability policy) |
| Integrity | ePHI not improperly altered or destroyed | `sql_validator.py` guarantees only `SELECT` statements ever reach the customer database — this app cannot write, update, or delete customer data by design. `deploy/backup.sh` backs up this app's *own* metadata DB (not the customer's data) |
| Transmission security | ePHI protected in transit | **This app does not terminate TLS itself.** `deploy/nginx-textsql.conf` is provided as an HTTPS-terminating reverse proxy — TLS is a *deployment* requirement, not something guaranteed by the code running with `plain HTTP` locally. Verify the actual deployed instance is HTTPS-only (browser cannot be pointed at a plain-HTTP backend) before handling real PHI. Groq API calls (see §1) go over HTTPS |

---

## 3. Access-control depth beyond the HIPAA table (this product's actual strength)

Beyond the baseline HIPAA checklist, QueryFloor's row/column-level access rules
(`access_rules.py`, `capabilities.py`) let an admin restrict *which columns* an
LLM-generated query can even see and *which rows* a given user can see —
"minimum necessary" access (a HIPAA Privacy Rule principle, not just Security
Rule) is closer to directly supported here than in a typical BI tool, because
restrictions apply before the LLM ever sees the schema, not just at the UI
layer.

---

## 4. What this document explicitly does NOT cover (organizational, not code)

- **Business Associate Agreements** — with Groq (see §1), with the hosting
  provider, and with anyone else with access to the systems this runs on.
- **Formal risk assessment** — a documented HIPAA Security Risk Analysis,
  which is itself a HIPAA requirement independent of any specific software.
- **Workforce training, sanctions policy, access authorization procedures** —
  all administrative safeguards under HIPAA, entirely organizational.
- **Physical safeguards** — facility access controls, workstation security,
  device/media disposal — depend entirely on whichever hosting provider is
  chosen (AWS/GCP/Azure all offer BAA-eligible, HIPAA-aligned infrastructure
  services, but the deploying org has to actually configure and use them
  correctly).
- **Breach notification procedure** — a documented plan for what happens if
  data is exposed; not something this codebase can produce.
- **Third-party penetration test / security audit** — everything hardened in
  this codebase (see `PROJECT_DOCUMENTATION.md` §6) has been reviewed and
  tested by this engineering session, not by an independent third party. A
  real security audit before onboarding a covered entity is strongly
  recommended, not optional.
- **Data residency / subprocessor list** — if a customer asks "where does my
  data physically live and who touches it," the honest answer today is: their
  own database (wherever they host it) + this app's metadata DB (wherever
  it's deployed) + Groq's API (see §1) + whatever hosting provider runs the
  containers. That subprocessor list needs to be documented and disclosed to
  any customer that asks, which is a standard part of a real BAA.

---

## 5. Recommended next steps, roughly in priority order

1. Resolve the Groq/PHI question (§1) — either a BAA-eligible LLM path, or a
   documented policy that only non-PHI-containing databases get connected.
2. Wire up centralized, retained log shipping (Sentry is already
   integration-ready via `SENTRY_DSN`; add a log aggregator for the JSON audit
   logs too).
3. Confirm TLS termination on the actual deployed instance — this is a
   deployment-config check, not a code change.
4. Get a real HIPAA risk assessment done by a compliance professional.
5. Get a third-party security review / penetration test.
6. Draft the organizational policies (workforce training, breach notification,
   access authorization procedure) — none of this is engineering work, all of
   it is required regardless of how good the code is.
