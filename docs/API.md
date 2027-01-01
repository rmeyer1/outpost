# Cloud Agents Dispatcher API

The HTTP API is the **primary interface** to the cloud-agents dispatcher.
`bin/agentctl` is a thin client over it (same flags, same output). Any
Tailnet client — Atlas, the grok bot harness, future tooling — speaks this API.

## Base URL and auth

- **Base URL:** this installation's API (`http://<host>:18443`). On a
  tailnet, resolve dynamically with `tailscale ip -4` on **this** host;
  do not hardcode the IP. Each Outpost install is independent.
- **Auth:** every endpoint requires `Authorization: Bearer <token>`
  (constant-time comparison). Missing/invalid token → `401 {"error":
  "unauthorized"}` with no information leakage.
- Tokens live in `config/api.yaml` (mode `600`) under `clients:` — one
  token per client (`atlas`, `grok-bot`).

### Adding a client

On this host (never print the token anywhere):

```bash
python3 - <<'EOF'
import secrets, yaml
p = "config/api.yaml"  # relative to this Outpost checkout
cfg = yaml.safe_load(open(p))
cfg["clients"]["new-client"] = secrets.token_urlsafe(32)
yaml.safe_dump(cfg, open(p, "w"))
EOF
chmod 600 config/api.yaml
```

Tokens are re-read when `api.yaml` changes. To be safe, restart the API:
Linux `sudo systemctl restart outpost`; macOS
`launchctl kickstart -k gui/$(id -u)/com.cloudagents.api`.

## Endpoints

All responses are JSON unless noted. Errors are `{"error": "message"}`.

### `POST /jobs` — submit

```json
{
  "type": "coding",
  "repo": "scratch",
  "base": "main",
  "task": "write a hello.py that prints hi",
  "engine": "auto",
  "provider": "supergrok",
  "model": "minimax/minimax-m2.5",
  "budget_usd": 2.0,
  "max_minutes": 30,
  "idempotency_key": "unique-per-request",
  "ref": "pull/8/head"
}
```

`model` is optional and only valid with `provider: "openrouter"` or
`provider: "local"`. For `local` (on-host OpenAI-compatible server,
zero marginal cost, no key) it is an id from `tiers.local.models`
(default `tiers.local.default_model`); `tiers.local.base_url` must be
reachable from inside the worker container (use the host's tailnet
address when the model server binds tailnet-only). For `openrouter`
it is an OpenRouter model id from the allowlist in
`config/spend.yaml` → `tiers.openrouter.models`:

| id | notes |
|----|-------|
| `deepseek/deepseek-v4-flash-0731` | default (cheap/fast); also the mid-flight SuperGrok → OpenRouter failover target |
| `minimax/minimax-m2.5` | $0.27 in / $0.95 out per 1M tokens, ~198K context (OpenRouter catalogue) |
| `deepseek/deepseek-v4-pro` | $0.90 in / $1.50 out per 1M tokens (OpenRouter catalogue; the 0423 release — still live, distinct from the newer `-0813` GA id) |

Omitting `model` (or passing `null`) uses the tier default
(`tiers.openrouter.default_model`, currently the DeepSeek flash model;
deployments still on the legacy singular `model:` key treat that value as
the default). `model` without `provider: "openrouter"` → 400; an unknown
model id → 400 naming the allowed ids. The selected model is stored on the
job (`or_model`), shown in `GET /jobs/<id>`, used by the broker's request
rewrite, and recorded in the manifest. Adding a model later is a
config-only change: one allowlist entry plus one `pricing.openrouter.models`
entry — no code change. (Pricing entries are ESTIMATES for attribution
only; the $25 rolling cap is enforced from key-usage deltas.)

`ref` is optional: a git branch, tag, or `pull/N/head` checked out after the
repo is prepared (strict charset: `[A-Za-z0-9/_.-]`, no `..`). It is stored
on the job, shown in `GET /jobs/<id>`, and recorded in the manifest.

`github_access` is optional (default `false`): when `true`, the runner
injects the host's own `gh` token as `GH_TOKEN` into that job's container
only, and the entrypoint configures git + `gh` so the agent can `git push`
and run `gh pr create`. Blocked with `400` when `github.enabled: false` in
`config/agents.yaml`. Each host needs `gh auth login` once before its first
`github_access` job.

### Agent GitHub access (`--github`)

By default the container never sees a GitHub credential (private repos are
host-seeded; see below). A job that needs to push code or open PRs opts in:

```bash
bin/agentctl submit --type coding --repo https://github.com/rmeyer1/rain-room.git \
  --github --task "Fix the bug and open a PR against main"
# or: POST /jobs with {"github_access": true, ...}
```

What happens:

1. The runner reads the host's token via `gh auth token` **before** the
   container starts (fail fast if the host isn't authenticated).
2. The token enters only that job's container as `GH_TOKEN`; it is
   registered for log redaction and excluded from the manifest's env dump.
3. The entrypoint verifies the token, then persists it to `gh`'s `hosts.yml`
   (mode 600) under both `/root` and `/work/home` — the hermes engine's
   terminal tool scrubs the environment, so file-based auth is what the
   agent's shells can actually read — configures a system-level git
   credential helper (`gh auth git-credential`), rewrites an SSH `origin`
   to https, and tells the agent it owns the git workflow: commit,
   `git push origin <branch>`, `gh pr create --title ... --body ...`.
4. The container is destroyed at job end, taking the token with it.

Security notes: the token acts as you on GitHub (whatever scopes your
`gh auth` granted), so `--github` is opt-in per job, never default. Set
`github.enabled: false` in `config/agents.yaml` to disable it host-wide.

### Host-seeded repos (private GitHub access without container credentials)

Repos listed under `repos.host_seeded` in `config/agents.yaml` are private:
the host (which holds the GitHub credential) clones the repo and injects the
tree into the container via `container cp`. The SSH clone URL never enters
the container — the container only ever sees the public allowlist entry
string (e.g. `https://github.com/rmeyer1/rain-room.git`) in `CA_REPO`. When
`ref` is given, the host checks out that ref before injecting.

- `type`: `coding` | `artifact` | `research` | `data`
- `engine`: `auto` (default) | `hermes` | `grok-build`. `auto` routes to
  hermes (the default); `grok-build` selects the xAI grok CLI headless
  worker (coding lane). If the requested engine is unavailable the
  registry falls back along its chain (e.g. `grok-build` → `hermes`).
- `provider`: `supergrok` | `openrouter` | `local` | `auto` (default;
  resolves via `routing.default_provider` in `config/spend.yaml`)
- `model`: model id (see the menu table above); requires
  `provider: openrouter` or `provider: local`
- `repo` must be on the allowlist (`config/agents.yaml` → `repos.allowlist`)
- `idempotency_key` makes resubmits safe: the same key returns the original
  job id with `"deduplicated": true`
- → `200 {"id": "job_20260912_...", "deduplicated": false}`
- → `400` on empty task, unknown repo, bad provider/type, `model` without
  `provider: "openrouter"`, or an unknown model id (the error names the
  allowed ids)

```bash
curl -s -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"type":"artifact","repo":"scratch","task":"build an Excel model","idempotency_key":"x1"}' \
  http://<this-host>:18443/jobs
```

### `GET /jobs?status=` — list

→ `200 {"jobs": [{"id","status","type","repo","engine_selected","provider","created_at"}]}`

### `GET /jobs/{id}` — status

The same view `agentctl status` prints: state, engine, provider, budget,
timestamps, attention flags, failover record, error, plus
`tokens: {prompt_tokens, completion_tokens, requests, estimated_usd}` and the
parsed `result` when present. → `404` for unknown job.

### `GET /jobs/{id}/logs?tail=N` — logs

→ `200 {"job_id": ..., "entries": [{"ts","kind","msg","raw"}]}` (`raw: true`
marks lines that weren't JSON). → `404` when no log file exists.

### `GET /jobs/{id}/manifest` — manifest

→ `200` with the job's `manifest.json` as parsed JSON. → `404` when absent.

### `POST /jobs/{id}/cancel` — cancel

→ `200 {"ok": true, "message": "cancel requested for ... (runner will destroy
the container)"}`. Already-terminal jobs return `200 {"ok": true,
"already_terminal": true, ...}`. → `404` for unknown job.

### `GET /attention` — hang-watchdog queue

→ `200 {"jobs": [{"id","elapsed_min","acked","type","engine_selected","provider"}]}`

### `POST /jobs/{id}/ack` — acknowledge

→ `200 {"ok": true, "message": "..."}` (idempotent). → `404` unknown job,
`409` when the job isn't awaiting attention.

### `GET /spend` — spend summary

```json
{
  "rolling_usd": 1.5234,
  "cap_usd": 25.0,
  "cap_window_days": 7.0,
  "recent": [
    {"job_id": "...", "prompt_tokens": 14872, "completion_tokens": 261,
     "requests": 3, "estimated_usd": 0.0005}
  ]
}
```

`rolling_usd` is the cash truth from OpenRouter key-usage deltas (the only
thing that counts toward the cap); `recent` is per-job token attribution.

### `GET /jobs/{id}/artifacts/{name}` — download an artifact

Binary download with `Content-Disposition: attachment`. Serves:

- files under `artifacts/<job-id>/` (nested paths allowed),
- the special names `repo.bundle` (`jobs/<job-id>/out/repo.bundle`) and
  `manifest.json` (`jobs/<job-id>/manifest.json`).

`{name}` is validated against path traversal (`..`, absolute paths → `400`).
→ `404` for unknown job or missing file.

```bash
curl -s -H "Authorization: Bearer $TOKEN" \
  -OJ http://<this-host>:18443/jobs/JOB_ID/artifacts/model.xlsx
```

## Security model

- **Tailnet-only bind.** The API binds the Tailscale IPv4 resolved at startup
  (`tailscale ip -4`), or `127.0.0.1` when fronted by `tailscale serve`. It
  refuses to bind `0.0.0.0`: unreachable from the LAN and from worker
  containers (which live on the container subnet and never see host tailnet
  services).
- **Bearer tokens per client**, stored mode-600 in `config/api.yaml`, compared
  in constant time, never logged.
- **TLS:** all tailnet traffic is WireGuard-encrypted, so the API serves
  plain HTTP on the Tailscale interface. `tailscale serve --https` was
  evaluated as an alternative: it works (verified end-to-end over
  `https://<machine>.ts.net:9444` with a valid bearer token), but without
  `--bg` the serve config is held by the CLI process rather than persisted,
  which fights automation — and the existing `:443`/`:9443` serve entries
  belong to other services (left untouched). Plain HTTP on the tailnet is
  the simpler, more robust choice here.
- **Secrets stay server-side.** The API never handles the SuperGrok
  credential or the OpenRouter key — those remain with the runner/broker on
  the Mac, exactly as before.
- **No logic duplication.** `service/dispatch.py` is the single implementation
  of every operation; `service/api.py` is transport only; `bin/agentctl` is a
  presentation-only HTTP client.

## Operations

- Linux: `outpost.service` (keep-alive via systemd). macOS:
  `com.cloudagents.api`.
- Logs: systemd journal (`journalctl -u outpost`) or the API process
  stdout (one line per request: client, method, path, status, ms —
  never tokens).
- Health check: `curl -H "Authorization: Bearer $TOKEN" http://<this-host>:18443/spend`
