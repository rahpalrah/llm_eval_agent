# Runbook: restore the production database

Scope: Azure Database for PostgreSQL Flexible Server behind EvalPlane (resource group `rg-evalplane-ci`,
Key Vault `kv-ep-prod-cdtaoy7au2gda`). Background and DR notes: [infra/README.md](../../infra/README.md).

## When to restore

| Situation | Action |
|---|---|
| Bad or destructive migration, accidental delete, data corruption | Point-in-time restore (PITR) to just before the event |
| Server or zone failure with HA enabled | Nothing: automatic failover. Only restore if data is also damaged |
| Region loss | Geo-restore into the paired region (needs geo-redundant backup) |
| Bad release without schema damage | Do not restore. Roll back the revision (`infra/release.ps1 -Rollback`) |

Restore is never in place. It always creates a **new server**; you then cut the app over to it.
Restore time cannot be earlier than the backup retention window (`postgresBackupRetentionDays`).

## Commands

```powershell
$rg = 'rg-evalplane-ci'
$src = '<postgres server name>'      # foundation output postgresName
$new = "$src-restored-$(Get-Date -Format yyyyMMddHHmm)"
$net = az postgres flexible-server show -g $rg -n $src --query network -o json | ConvertFrom-Json

# Point in time (UTC)
az postgres flexible-server restore -g $rg -n $new --source-server $src --restore-time 2026-12-08T10:15:00Z `
  --subnet $net.delegatedSubnetResourceId --private-dns-zone $net.privateDnsZoneArmResourceId

# Region loss: geo-restore (subnet and DNS zone must exist in the target region; deploy foundation.bicep there first)
az postgres flexible-server geo-restore -g $rg -n $new --source-server $src --location <paired region> `
  --subnet <subnet id in target region> --private-dns-zone <zone id in target region>
```

The restored server keeps the source admin login and password, so the existing `database-url` credentials work.

## Verify before cutover

The server is private, so run these from a host inside the VNet (jump box, or a Container Apps job). Use the
`database-url` secret, replacing the host with the restored server's FQDN.

```sql
SELECT count(*) FROM projects;
SELECT count(*) FROM api_keys;
SELECT count(*) FROM runs;
SELECT count(*) FROM eval_results;
SELECT name, applied_at FROM schema_migrations ORDER BY name DESC LIMIT 1;  -- table is created by api/app/migrate.py
```

The latest migration must equal the one the running image expects (highest `db/migrations/NNN_*.sql`). If the restore
point predates a migration, run the migration job against the restored server before cutover.

## Cut the app over

```powershell
$vault = 'kv-ep-prod-cdtaoy7au2gda'
$url = az keyvault secret show --vault-name $vault -n database-url --query value -o tsv
$fqdn = az postgres flexible-server show -g $rg -n $new --query fullyQualifiedDomainName -o tsv
$oldHost = ([uri]($url -replace '^postgres(ql)?://', 'http://')).Host
az keyvault secret set --vault-name $vault -n database-url --value ($url.Replace($oldHost, $fqdn)) --output none
```

`database-url` is a Key Vault reference on the container apps, and secrets are read when a revision starts, so
restart them: `az containerapp revision restart -g $rg -n <prefix>-api --revision <active revision>`, the same for
`<prefix>-worker`, and re-run the `<prefix>-migrate` job if needed. A release (`infra/release.ps1`) also works.
Then check `/health/ready` and the authenticated smoke (`tests/deployment_smoke.py`).

To undo, set `database-url` back to the previous secret version and restart again. Keep the old server until the
restored one has run cleanly for a few days, then delete it. Update `foundation.bicep` parameters or redeploy
with the new server name so infrastructure-as-code does not recreate the old one.

## Drill (quarterly)

Run once per quarter, and after any change to the database tier or networking:

```powershell
./infra/restore-drill.ps1 -SourceServer <postgres server name> -DryRun     # review the commands
./infra/restore-drill.ps1 -SourceServer <postgres server name>              # PITR to now-15m, verify, delete
./infra/restore-drill.ps1 -SourceServer <postgres server name> -GeoRestore -GeoLocation <paired region> -SubnetId <id> -PrivateDnsZoneId <id>
```

The script times the restore, compares row counts and the latest migration (needs `psql` with network reach to the
VNet; otherwise it marks the checks SKIPPED and you run the SQL above), writes
`docs/runbooks/drills/restore-drill-<timestamp>.md`, and deletes the drill server unless `-KeepServer`.
Copy the measured numbers into the table below and commit the report.

## RTO / RPO

| Scenario | RTO (restore + cutover) | RPO | Last measured |
|---|---|---|---|
| Point-in-time restore, same region | to be measured in first drill | to be measured in first drill | never |
| Geo-restore, paired region | to be measured in first drill | to be measured in first drill | never |

Targets from infra/README (unverified until measured): zone failure RPO ~0, region loss RTO a few hours, RPO up to ~1 h.

## Related secrets

The Fernet `secret-key` is not in the database. Without it, stored target and webhook secrets cannot be decrypted
after a restore, so keep the offline copy described in infra/README.md.
