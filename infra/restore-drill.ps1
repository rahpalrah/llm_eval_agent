<#
.SYNOPSIS
  EvalPlane database restore drill: restore the Postgres Flexible Server to a throwaway server, verify, time it, delete it.
.DESCRIPTION
  1. Resolves the source server's network settings (private subnet + DNS zone) and admin credentials (Key Vault
     secret `database-url`).
  2. Restores to `<source>-drill-<yyyyMMddHHmm>` (point-in-time, or geo-restore with -GeoRestore) and times it.
  3. Compares row counts (projects, api_keys, runs, eval_results) and the latest applied migration
     (`schema_migrations`, written by api/app/migrate.py) between source and drill, using psql.
  4. Writes a markdown report, then deletes the drill server in a finally block unless -KeepServer.

  Dry run: -DryRun (or -WhatIf) prints every az/psql command and creates nothing.

  The server uses private access (VNet-injected), so psql only works from a host that can reach the VNet
  (jump box, Cloud Shell in the VNet, or a Container Apps job). Without psql or network reach, the data checks are
  reported as SKIPPED and the runbook (docs/runbooks/restore.md) lists the manual queries.
.EXAMPLE
  ./restore-drill.ps1 -DryRun -SourceServer evalplane-prod-xxxxx
.EXAMPLE
  ./restore-drill.ps1 -SourceServer evalplane-prod-xxxxx -RestoreTime (Get-Date).ToUniversalTime().AddHours(-1)
.EXAMPLE
  ./restore-drill.ps1 -SourceServer evalplane-prod-xxxxx -GeoRestore -GeoLocation northeurope -SubnetId <id> -PrivateDnsZoneId <id>
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string] $ResourceGroup = 'rg-evalplane-ci',
    [Parameter(Mandatory)] [string] $SourceServer,
    [string] $VaultName = 'kv-ep-prod-cdtaoy7au2gda',
    [datetime] $RestoreTime = ((Get-Date).ToUniversalTime().AddMinutes(-15)),
    [switch] $GeoRestore,
    [string] $GeoLocation,
    [string] $SubnetId,
    [string] $PrivateDnsZoneId,
    [switch] $KeepServer,
    [switch] $DryRun,
    [string] $ReportDir
)

$ErrorActionPreference = 'Stop'
$env:AZURE_CORE_ONLY_SHOW_ERRORS = 'true'
if (-not $ReportDir) { $ReportDir = Join-Path (Split-Path $PSScriptRoot -Parent) 'docs/runbooks/drills' }
$dry = $DryRun.IsPresent -or $WhatIfPreference
$WhatIfPreference = $false   # we handle dry-run ourselves; keep file/cmdlet behavior normal

$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddHHmm')
$drill = "$SourceServer-drill-$stamp"
$tables = @('projects', 'api_keys', 'runs', 'eval_results')
$restoreUtc = $RestoreTime.ToUniversalTime().ToString("yyyy-MM-dd'T'HH:mm:ss'Z'")
$mode = 'point-in-time'
if ($GeoRestore) { $mode = 'geo-restore' }

function Invoke-Azure {
    # Plain function (no param block) so az flags such as `-o` are never bound as PowerShell parameters.
    $Arguments = $args
    if ($dry) { Write-Host ("DRY-RUN az " + ($Arguments -join ' ')); return $null }
    $ErrorActionPreference = 'Continue'
    $result = & az @Arguments
    if ($LASTEXITCODE -ne 0) { throw "az $($Arguments[0..2] -join ' ') failed with exit code $LASTEXITCODE" }
    $result
}

function Get-DbConn([string] $DatabaseUrl, [string] $HostOverride) {
    if ($DatabaseUrl -notmatch '^postgres(?:ql)?://([^:]+):([^@]*)@([^:/]+):?(\d*)/([^?]+)') { throw 'database-url secret has an unexpected format' }
    $h = $Matches[3]
    if ($HostOverride) { $h = $HostOverride }
    @{ User = [uri]::UnescapeDataString($Matches[1]); Password = [uri]::UnescapeDataString($Matches[2]); Host = $h; Db = $Matches[5] }
}

function Invoke-Psql($Conn, [string] $Sql) {
    # Credentials go through the environment, never the command line.
    $env:PGHOST = $Conn.Host; $env:PGUSER = $Conn.User; $env:PGPASSWORD = $Conn.Password
    $env:PGDATABASE = $Conn.Db; $env:PGSSLMODE = 'require'; $env:PGCONNECT_TIMEOUT = '15'
    try {
        $ErrorActionPreference = 'Continue'
        $out = & psql -X -A -t -c $Sql
        if ($LASTEXITCODE -ne 0) { throw "psql failed with exit code $LASTEXITCODE" }
        ($out | Out-String).Trim()
    } finally {
        Remove-Item Env:PGPASSWORD, Env:PGHOST, Env:PGUSER, Env:PGDATABASE -ErrorAction SilentlyContinue
    }
}

function Get-Snapshot($Conn) {
    $snap = [ordered]@{}
    foreach ($t in $tables) { $snap[$t] = [long](Invoke-Psql $Conn "SELECT count(*) FROM $t") }
    $snap['latest_migration'] = Invoke-Psql $Conn 'SELECT name FROM schema_migrations ORDER BY name DESC LIMIT 1'
    $snap
}

$report = New-Object System.Collections.Generic.List[string]
$restoreSeconds = $null
$checks = 'SKIPPED'
$rows = @()
$failure = $null
$created = $false

Write-Host "restore drill: source=$SourceServer drill=$drill mode=$mode restore-time=$restoreUtc dry-run=$dry"

try {
    # 1. Source settings
    $src = Invoke-Azure postgres flexible-server show -g $ResourceGroup -n $SourceServer -o json
    $srcObj = $null
    if ($src) { $srcObj = $src | ConvertFrom-Json }
    if (-not $SubnetId -and $srcObj) { $SubnetId = $srcObj.network.delegatedSubnetResourceId }
    if (-not $PrivateDnsZoneId -and $srcObj) { $PrivateDnsZoneId = $srcObj.network.privateDnsZoneArmResourceId }
    if ($dry) {
        if (-not $SubnetId) { $SubnetId = '<source delegatedSubnetResourceId>' }
        if (-not $PrivateDnsZoneId) { $PrivateDnsZoneId = '<source privateDnsZoneArmResourceId>' }
    }
    if ($GeoRestore -and -not $GeoLocation) { throw '-GeoRestore needs -GeoLocation (target region) and a -SubnetId/-PrivateDnsZoneId in that region' }

    # 2. Restore (timed)
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    if ($GeoRestore) {
        Invoke-Azure postgres flexible-server geo-restore -g $ResourceGroup -n $drill --source-server $SourceServer `
            --location $GeoLocation --subnet $SubnetId --private-dns-zone $PrivateDnsZoneId -o none | Out-Null
    } else {
        Invoke-Azure postgres flexible-server restore -g $ResourceGroup -n $drill --source-server $SourceServer `
            --restore-time $restoreUtc --subnet $SubnetId --private-dns-zone $PrivateDnsZoneId -o none | Out-Null
    }
    $created = $true
    if (-not $dry) {
        for ($i = 0; $i -lt 120; $i++) {
            $state = Invoke-Azure postgres flexible-server show -g $ResourceGroup -n $drill --query state -o tsv
            if ($state -eq 'Ready') { break }
            Start-Sleep -Seconds 30
        }
        if ($state -ne 'Ready') { throw "Drill server never reached Ready (state: $state)" }
    } else {
        Invoke-Azure postgres flexible-server show -g $ResourceGroup -n $drill --query state -o tsv | Out-Null
    }
    $sw.Stop()
    $restoreSeconds = [int]$sw.Elapsed.TotalSeconds

    # 3. Verification
    $secret = Invoke-Azure keyvault secret show --vault-name $VaultName -n database-url --query value -o tsv
    $psqlOk = [bool](Get-Command psql -ErrorAction SilentlyContinue)
    if ($dry) {
        Write-Host "DRY-RUN psql (source and drill, credentials via PG* env vars):"
        foreach ($t in $tables) { Write-Host "  SELECT count(*) FROM $t" }
        Write-Host '  SELECT name FROM schema_migrations ORDER BY name DESC LIMIT 1'
    } elseif (-not $psqlOk) {
        Write-Warning 'psql not found: data checks SKIPPED. Run the queries in docs/runbooks/restore.md manually.'
    } else {
        $srcConn = Get-DbConn $secret ''
        $drillHost = ($srcObj.fullyQualifiedDomainName -replace [regex]::Escape($SourceServer), $drill)
        $drillConn = Get-DbConn $secret $drillHost
        try {
            $a = Get-Snapshot $srcConn
            $b = Get-Snapshot $drillConn
            $checks = 'OK'
            foreach ($k in $a.Keys) {
                $status = 'match'
                if ("$($a[$k])" -ne "$($b[$k])") { $status = 'differs' }
                $rows += [pscustomobject]@{ Check = $k; Source = $a[$k]; Drill = $b[$k]; Status = $status }
            }
            if ($rows | Where-Object { $_.Status -eq 'differs' }) { $checks = 'DIFFERENCES (expected only for writes after the restore point)' }
        } catch {
            $checks = "SKIPPED (could not reach a server with psql: $($_.Exception.Message))"
            Write-Warning $checks
        }
    }
} catch {
    $failure = $_.Exception.Message
    Write-Warning "Drill failed: $failure"
} finally {
    if ($KeepServer) {
        Write-Warning "-KeepServer set: $drill still exists and is billed. Delete it with: az postgres flexible-server delete -g $ResourceGroup -n $drill --yes"
    } elseif ($created -or $dry) {
        try { Invoke-Azure postgres flexible-server delete -g $ResourceGroup -n $drill --yes } catch { Write-Warning "Cleanup FAILED, delete $drill manually: $($_.Exception.Message)" }
    }
}

# 4. Report
$rtoText = 'n/a'
if ($dry) { $rtoText = 'n/a (dry run)' } elseif ($null -ne $restoreSeconds) { $rtoText = "$restoreSeconds s ($([math]::Round($restoreSeconds / 60, 1)) min)" }
$gapText = 'n/a'
if (-not $GeoRestore) { $gapText = "restore point is $restoreUtc; data gap = time between that point and the incident" }
$report.Add("# Restore drill $stamp")
$report.Add('')
$report.Add("- Mode: $mode")
$report.Add("- Source server: $SourceServer (resource group $ResourceGroup)")
$report.Add("- Drill server: $drill (kept: $($KeepServer.IsPresent))")
$report.Add("- Restore point: $restoreUtc")
$report.Add("- Measured restore time (RTO component): $rtoText")
$report.Add("- RPO note: $gapText")
$report.Add("- Data checks: $checks")
if ($failure) { $report.Add("- FAILURE: $failure") }
if ($rows.Count -gt 0) {
    $report.Add(''); $report.Add('| Check | Source | Drill | Status |'); $report.Add('|---|---|---|---|')
    foreach ($r in $rows) { $report.Add("| $($r.Check) | $($r.Source) | $($r.Drill) | $($r.Status) |") }
}
$reportPath = Join-Path $ReportDir "restore-drill-$stamp.md"
if ($dry) {
    Write-Host "DRY-RUN: would write report to $reportPath"
    Write-Host ($report -join [Environment]::NewLine)
} else {
    New-Item -ItemType Directory -Force -Path $ReportDir | Out-Null
    $report | Out-File -FilePath $reportPath -Encoding utf8
    Write-Host "report: $reportPath"
}
if ($failure) { exit 1 }
