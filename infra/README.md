# EvalPlane infrastructure (Azure Container Apps + Postgres Flexible Server)

| File | Purpose |
|---|---|
| `foundation.bicep` | Log Analytics, App Insights, ACR, Key Vault (RBAC), runtime managed identity, VNet + delegated subnets, Postgres Flexible Server (private access, optional zone-redundant HA), Container Apps environment, `database-url` secret, optional Azure OpenAI role |
| `modules/openai-role.bicep` | `Cognitive Services OpenAI User` on an existing Azure OpenAI account (any RG) |
| `app.bicep` | `api` (HTTPS, multiple revisions, HTTP scale rule, 3 probes), `worker` (no ingress), `otel-collector` (internal ingress) |
| `migration-job.bicep` | Container Apps Job running `python -m app.migrate` |
| `monitoring.bicep` | Alerts: 5xx, restarts, p95 latency, job failures, project spending cap reached, Postgres CPU and storage; action group by email |
| `foundation.{dev,prod}.bicepparam` | Per-environment parameters for the foundation |
| `release.ps1` | build, push, migrate, new revision at 0%, smoke, 10% then 100% with bake, auto-rollback |

Key Vault secrets the apps expect (names are fixed): `database-url` (written by `foundation.bicep`),
`bootstrap-token`, `secret-key` (Fernet), and optionally `azure-openai-key`, `otel-ingest-key`.

## First-time bootstrap

Prereqs: Azure CLI >= 2.60 with `az extension add -n containerapp`, PowerShell 7, an Owner (or Contributor + User Access Administrator) account.

```powershell
# 1. Login and target
az login
az account set --subscription <SUBSCRIPTION_ID>
$rg = 'rg-evalplane-prod'; $loc = 'westeurope'    # pick a region WITH availability zones for prod HA
az group create -n $rg -l $loc

# 2. Foundation (VNet, Postgres, Key Vault, ACR, identity, environment). ~15-20 min for Postgres.
$env:EVALPLANE_PG_PASSWORD = [Convert]::ToBase64String((1..30 | % { Get-Random -Max 256 }) -as [byte[]]) # or your generator
Copy-Item infra/foundation.example.bicepparam infra/foundation.prod.bicepparam   # gitignored: edit names/sizes
az deployment group create -g $rg -n evalplane-prod-foundation -f infra/foundation.bicep -p infra/foundation.prod.bicepparam
$f = az deployment group show -g $rg -n evalplane-prod-foundation --query properties.outputs -o json | ConvertFrom-Json
$vault = $f.vaultName.value

# 3. Secrets (you need Key Vault Secrets Officer on the vault)
$me = az ad signed-in-user show --query id -o tsv
az role assignment create --assignee $me --role "Key Vault Secrets Officer" --scope (az keyvault show -n $vault --query id -o tsv)
az keyvault secret set --vault-name $vault -n bootstrap-token --value ([guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')) --output none
az keyvault secret set --vault-name $vault -n secret-key --value (python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())") --output none
# Optional, only when NOT using keyless Azure OpenAI:
# az keyvault secret set --vault-name $vault -n azure-openai-key --value <key>   (then release with -AzureOpenAiKeyInVault)

# 4. GitHub OIDC federated credential (no client secret stored in GitHub)
$app = az ad app create --display-name evalplane-github-deploy --query appId -o tsv
az ad sp create --id $app
az ad app federated-credential create --id $app --parameters '{"name":"gh-tags","issuer":"https://token.actions.githubusercontent.com","subject":"repo:<ORG>/<REPO>:environment:prod","audiences":["api://AzureADTokenExchange"]}'
$rgId = az group show -n $rg --query id -o tsv
az role assignment create --assignee $app --role Contributor --scope $rgId
az role assignment create --assignee $app --role "User Access Administrator" --scope $rgId   # only if release should manage role assignments; otherwise omit
# GitHub environment `prod` (add required reviewers) -> variables: AZURE_CLIENT_ID=$app, AZURE_TENANT_ID, AZURE_SUBSCRIPTION_ID,
#   AZURE_RESOURCE_GROUP=$rg, AZURE_OPENAI_ENDPOINT, AZURE_OPENAI_DEFAULT_DEPLOYMENT, ALERT_EMAIL, BAKE_SECONDS(optional)

# 5. First deploy (manual; later ones come from tag pushes). With no previous revision and no smoke key,
#    release.ps1 checks readiness only; the authenticated checks start once a smoke key exists (step 6).
./infra/release.ps1 -ResourceGroup $rg -Environment prod -Tag v0.1.0 -DeployMonitoring -AlertEmail oncall@example.com
```

```powershell
# 6. Bootstrap the first project and admin key (one time). The key is shown ONCE; store it in your secret manager.
$base = az containerapp show -g $rg -n evalplane-prod-api --query properties.configuration.ingress.fqdn -o tsv
$token = az keyvault secret show --vault-name $vault -n bootstrap-token --query value -o tsv
curl -sS -X POST "https://$base/v1/projects" -H "Authorization: Bearer $token" -H "Content-Type: application/json" -d '{"name":"platform"}'
# -> response contains the ep_live_... admin key. Create a second `operator` key for CI smoke and an `ingest` key for the collector:
#    POST /v1/api-keys {"name":"ci-smoke","role":"operator"}  and  {"name":"otel-collector","role":"ingest"}
# GitHub environment secret EVALPLANE_SMOKE_API_KEY = the smoke key.
az keyvault secret set --vault-name $vault -n otel-ingest-key --value <ingest key>
# then redeploy with -OtelIngestKeyInVault so the collector forwards authenticated traffic.
```

Rotate the `bootstrap-token` after step 6 (new secret version, restart the revision) or leave it; it only permits `POST /v1/projects`.

## Release flow (what `release.ps1` / `release.yml` do)

1. `az acr build` produces `evalplane@sha256:...` (remote build; deploys always use the digest).
2. The migration job is updated to the new image and run to completion. Failure aborts before any new code runs.
3. `app.bicep` deploys a new revision with the previous revision pinned at 100% (new one gets 0%).
4. Smoke on the revision's own FQDN: `/health/ready`, authenticated `/v1/projects/me`, unauthenticated = 401.
5. Traffic 10% -> bake (default 180 s in CI, health checks every 15 s) -> 100%.
6. Any failure after step 3 restores 100% to the previous revision and deactivates the new one. After 100%,
   `release.yml` runs `tests/deployment_smoke.py` (dataset, run, gate) and rolls back if that fails.
7. Revisions older than the rollback target are deactivated.

Migrations are **forward-only** and must be backward compatible with the previous revision (expand now, contract in
a later release). A rollback never reverts the schema.

## Runbook

### Roll back manually
```powershell
az containerapp revision list -g $rg -n evalplane-prod-api -o table      # find the previous revision
./infra/release.ps1 -ResourceGroup $rg -Environment prod -Rollback -PreviousRevision <prev> -NewRevision <bad>
# or: az containerapp ingress traffic set -g $rg -n evalplane-prod-api --revision-weight <prev>=100
# reactivate an inactive revision first if needed: az containerapp revision activate ...
```
If the bad release included a destructive migration, restore data instead (below). Worker is single-revision: roll it
back with `az containerapp update -n evalplane-prod-worker --image <old digest>`.

### Backup and restore (PITR)
Postgres Flexible Server keeps automated backups (`postgresBackupRetentionDays`, 35 in prod) with point-in-time restore.
```powershell
az postgres flexible-server restore -g $rg -n evalplane-prod-restored --source-server <postgresName> `
  --restore-time "2026-12-08T10:15:00Z" --subnet <postgres subnet id> --private-dns-zone <zone id>
```
Then put the restored server's host into the `database-url` secret (new version), and create a new API revision
(`az containerapp revision restart` or a release). Restore time cannot be earlier than the retention window. Practise this
quarterly against dev. Key Vault has soft delete (90 d) and purge protection; Fernet `secret-key` loss makes stored target
secrets/webhook secrets unreadable, so keep an offline copy in a separate vault.

### Disaster recovery
- Zone failure: prod uses `postgresHighAvailability = ZoneRedundant` (automatic failover, RPO ~0) and the Container Apps
  replicas spread across zones in zone-enabled regions.
- Region loss: prod enables geo-redundant backups (`postgresGeoRedundantBackup`). Recovery = `az postgres flexible-server geo-restore`
  into the paired region, deploy `foundation.bicep` there (new prefix/address space), restore secrets from the offline copy,
  run `release.ps1`, repoint DNS. Expected RTO a few hours, RPO up to ~1 h. Not automated; rehearse it.
- Images live in ACR (Standard); enable geo-replication (Premium) if the registry region is part of the failure domain.

### Scaling
- API: HTTP rule `apiConcurrentRequests` (50) between `apiMinReplicas` and `apiMaxReplicas` (`release.ps1` presets: dev 1-3, prod 2-10).
- Worker: CPU rule 70%, 1-5 replicas. Job claim uses `FOR UPDATE SKIP LOCKED`, so more replicas are safe.
- Postgres: first scale vertically (`az postgres flexible-server update --sku-name ...`, brief restart; with HA the failover is short),
  watch the `pg-cpu` and `pg-storage` alerts. Beyond roughly 200 jobs/s revisit the Postgres queue (ARCHITECTURE ADR-001).
- OTel collector: pinned to one replica because `tail_sampling` is stateful. To scale out, add a loadbalancing-exporter tier
  keyed by trace ID before the sampling tier.

### Troubleshooting
- Revision stuck: `az containerapp logs show -g $rg -n evalplane-prod-api --revision <rev> --follow`, and `revision show` for probe failures.
- Key Vault reference errors: confirm the identity has `Key Vault Secrets User` and the secret name exists (names listed above).
- Migration failure: `az containerapp job execution list -g $rg -n evalplane-prod-migrate`; logs in Log Analytics (`ContainerAppConsoleLogs_CL`).

## Notes and assumptions
- Azure OpenAI: pass `openAiAccountName`/`openAiResourceGroup` in the foundation param file to grant `Cognitive Services OpenAI User`;
  the app sets `AZURE_CLIENT_ID` so `azure-identity` uses the user-assigned identity (keyless). `azure-openai-key` is optional.
- A single managed identity serves api, worker, collector and migration job. Postgres uses the admin login from `database-url`;
  create a least-privilege application role (and separate migration role) as a hardening step.
- The collector ingests OTLP/HTTP on internal port 4318 only (gRPC 4317 works in compose, not exposed on the Container Apps ingress here).
- The p95 alert queries Application Insights `requests`; the API must emit request telemetry (it receives `APPLICATIONINSIGHTS_CONNECTION_STRING`).
  The job-failure alert reads `ContainerAppSystemLogs_CL`; adjust the query if you move to resource-specific tables.
- Trivy action is pinned to an exact tag because it publishes no floating major tag.

## Cost notes (list prices, order of magnitude, verify with the Azure calculator)
- prod: Postgres D2ds_v5 zone-redundant HA (~2x compute) + 128 GB storage is the largest line (a few hundred USD/month); Container Apps
  consumption at 2 x 0.5 vCPU API + worker + collector is roughly 60-100 USD/month; Log Analytics scales with ingestion (30-90 d retention);
  ACR Standard ~20 USD; Key Vault and App Insights are minor.
- dev: Burstable B1ms (~15-25 USD), 1 API replica, no HA. Stop the Postgres server when idle (`az postgres flexible-server stop`) to save compute.
- Levers: lower `apiMinReplicas`, drop `postgresGeoRedundantBackup`, shorten `logRetentionDays`, sample traces in the collector (10% + errors/slow).
