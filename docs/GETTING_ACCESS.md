# Getting access to EvalPlane

Two paths: run your own copy (engineers), or get a key on the hosted instance (testers and clients).

## 1. Engineers: self-host

Requires Docker.

1. Clone the repository and copy the environment file: `Copy-Item .env.example .env`.
2. Fill in the two required values, `EVALPLANE_BOOTSTRAP_TOKEN` and `EVALPLANE_SECRET_KEY` (random strings, for example
   `python -c "import secrets; print(secrets.token_urlsafe(32))"`), plus a judge provider if you want LLM judges.
3. Start it: `docker compose up --build -d --wait`. The API is on `http://127.0.0.1:8000`, the console at `/console`.
4. Create a project with the bootstrap token:

```powershell
$r = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/v1/projects `
  -Headers @{ 'X-Bootstrap-Token' = $env:EVALPLANE_BOOTSTRAP_TOKEN } `
  -ContentType 'application/json' -Body '{"name":"my-project"}'
$r.api_key    # ep_live_... admin key, shown once
```

The response has three fields: `project` (the project object), `api_key` (a string, the admin key) and `key_id`.
See the [README](../README.md#run-locally) for the smoke test and the full environment reference.

## 2. Testers and clients on the hosted instance

You do not need the bootstrap token. The operator creates one project per client and sends you a key.

**Operator steps**

```powershell
az login
./infra/issue-key.ps1 -ApiUrl https://<api fqdn> -ProjectName "Acme pilot" -OutFile .\acme.key
# optional: -SpendCapUsd 50  (monthly cap), -ExpiresInDays 90  (key expiry)
```

The script reads `bootstrap-token` from Key Vault, creates the project, and prints only the key prefix and project id.
The full key goes to `-OutFile`, or to the clipboard when no file is given. Share it through a password manager share
(1Password, Bitwarden, Key Vault secret share), never email or chat, then delete the file and clear the clipboard.
The key is shown once; the server stores only a hash, so a lost key cannot be recovered, only replaced.

Expiry and spend cap: API key expiry and a per-project monthly spend cap are in progress (separate PRs). Until they
land, `-ExpiresInDays` only prints a warning (the key uses the server default lifetime) and `-SpendCapUsd` is stored in
project settings as `spend_cap_usd_monthly` but not enforced. The script will pass both through once the API supports
them.

**Tester steps**

Use the key as `Authorization: Bearer ep_live_...` against the hosted URL. An admin key can manage its own project:
datasets, runs, gates, judges, webhooks and further keys (`POST /v1/api-keys` with a role of `admin`, `operator` or
`ingest`). It sees only its own project. Start with [docs/INTEGRATION.md](INTEGRATION.md), and call `GET /v1/projects/me`
first to confirm the key works.

**Lost or leaked key**

Tell the operator immediately. The operator lists keys with `GET /v1/api-keys` (using another admin key for that
project) and revokes the bad one with `DELETE /v1/api-keys/{id}`; the key id is returned by `issue-key.ps1` as
`key id`. If no admin key for the project remains, the operator creates a new project or key with `issue-key.ps1`.
Revoke first, then issue a replacement through the same secure channel.
