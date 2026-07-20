# QueryFloor agent pipeline

Four role-scoped subagents for building QueryFloor changes safely. Each is a
separate `.claude/agents/*.md` with its own system prompt and a **fresh
context** — the reviewer in particular never sees the coder's reasoning, so it
has no bias to defend the code.

| Agent | Role | Tools | Edits code? |
|---|---|---|---|
| `queryfloor-planner` | Explores first (multi-tenant / JWT / column-security), designs the change, lists exact files to touch | Read/Grep/Glob/Bash | No |
| `queryfloor-coder` | Implements the plan; **flags any tenant-isolation/RBAC change** | Read/Edit/Write/Grep/Glob/Bash | Yes |
| `queryfloor-tester` | Runs `pytest` after each change; no regressions + new tests required | Bash/Read/Grep/Glob | No |
| `queryfloor-reviewer` | Ruthless security review vs the QueryFloor checklist (IDOR / SQL-injection / column-security / JWT) | Read/Grep/Glob/Bash | No |

## The loop (orchestrated by the main session)

Subagents can't call each other, so the main Claude session runs the pipeline:

1. **Plan** — spawn `queryfloor-planner` with the feature request. It returns a
   file-level plan (explicit "files to touch", security-sensitive files flagged).
2. **Code** — spawn `queryfloor-coder` with the plan. It implements + writes
   tests and **flags any isolation/RBAC logic it changed**.
3. **Test** — spawn `queryfloor-tester`. It runs the full suite.
   - **FAIL → back to the coder** with the exact failures. Repeat, **max 3
     attempts**. After the 3rd failure, stop and surface what's still red to the
     user instead of thrashing.
   - **PASS** (no regressions vs the current green baseline + new tests exist) → continue.
4. **Review** — spawn `queryfloor-reviewer` (fresh context) with the diff. It
   walks the 4-point checklist. If it finds a CRITICAL/HIGH issue, route back to
   the coder (counts against nothing — security findings always get fixed),
   then re-test, then re-review.
5. **Ship** — only after tester is green AND reviewer signs off: commit + push
   (never open a PR unless the user asks).

## Notes
- **Test baseline:** the full suite is currently ~271 tests on the active
  branch (older project notes say 107 — stale; the suite has grown). The tester
  enforces *zero new failures vs the pre-change baseline*, not a fixed number.
- **Security is non-negotiable:** the coder must never remove an `org_scope`
  call, an auth dependency, a `sql_validator` gate, or a row/column filter to
  make something work. The reviewer's fresh context is the backstop.
- To run a step manually, ask the main session e.g. *"planner se X ka plan
  banwao"*, or invoke the agent by name.
