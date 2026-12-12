<#
.SYNOPSIS
  EvalPlane release: build -> push -> migrate -> new revision at 0% -> smoke -> 10% -> bake -> 100%, rollback on failure.
.DESCRIPTION
  Requires: az CLI (logged in; `az extension add -n containerapp`), foundation.bicep already deployed.
  The API runs in multiple-revision mode. The new revision is created with 0% traffic, smoke-tested through
  its own revision FQDN, then shifted 10% -> 100% with a bake period and health checks between steps.
  Any failure after traffic starts to move restores 100% to the previous revision and deactivates the new one.
  Migrations MUST be backward compatible with the previous revision (expand/contract), because the old and
  new revisions overlap and a rollback does not revert the schema.
.EXAMPLE
  ./release.ps1 -ResourceGroup rg-evalplane-prod -Environment prod -Tag v1.2.0 -AlertEmail oncall@example.com
.EXAMPLE
  ./release.ps1 -ResourceGroup rg-evalplane-prod -Image acr.azurecr.io/evalplane@sha256:... -SkipBuild
.EXAMPLE
  ./release.ps1 -ResourceGroup rg-evalplane-prod -Rollback -PreviousRevision evalplane-prod-api--r1 -NewRevision evalplane-prod-api--r2
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $ResourceGroup,
    [ValidateSet('dev', 'prod')] [string] $Environment = 'prod',
    [string] $Tag = (Get-Date -Format 'yyyyMMdd-HHmmss'),
    [string] $Image,
    [switch] $SkipBuild,
    [string] $FoundationDeployment,
    [string] $AppPrefix,
    [string] $AzureOpenAiEndpoint = '',
    [string] $AzureOpenAiDefaultDeployment = '',
    [string] $AzureOpenAiModel = '',
    [string] $AzureOpenAiRpm = '',
    [string] $AzureOpenAiTpm = '',
    [string] $AzureOpenAiEmbeddingDeployment = '',
    [string] $AzureOpenAiPricePer1M = '',
    [string] $KeyDefaultTtlDays = '',
    [string] $DefaultSpendCapUsd = '',
    [switch] $AzureOpenAiKeyInVault,
    [switch] $OtelIngestKeyInVault,
    [string] $AlertEmail = '',
    [switch] $DeployMonitoring,
    [string[]] $AllowedIpRanges = @(),
    [int[]] $TrafficSteps = @(10, 100),
    [int] $BakeSeconds = 120,
    [securestring] $SmokeApiKey,
    [switch] $Rollback,
    [string] $PreviousRevision,
    [string] $NewRevision
)

$ErrorActionPreference = 'Stop'
# Windows PowerShell 5.1 turns any native stderr line into a terminating error under 'Stop'.
# Silence az warnings, and judge az calls by exit code only (see Invoke-Azure / Invoke-AzQuiet).
$env:AZURE_CORE_ONLY_SHOW_ERRORS = 'true'
function Invoke-AzQuiet {
    # Plain function (no param block): passes every argument, e.g. `-o tsv`, straight to az.
    $ErrorActionPreference = 'Continue'
    & az @args 2>$null
}
if (-not $AppPrefix) { $AppPrefix = "evalplane-$Environment" }
if (-not $FoundationDeployment) { $FoundationDeployment = "$AppPrefix-foundation" }
$ApiName = "$AppPrefix-api"
$JobName = "$AppPrefix-migrate"
$scale = @{
    dev  = @{ apiMin = 1; apiMax = 3;  workerMin = 1; workerMax = 2 }
    prod = @{ apiMin = 2; apiMax = 10; workerMin = 1; workerMax = 5 }
}[$Environment]

function Invoke-Azure {
    # Plain function (no param block) so az flags such as `-o` are never bound as PowerShell common parameters.
    $Arguments = $args
    $ErrorActionPreference = 'Continue'
    $result = & az @Arguments
    if ($LASTEXITCODE -ne 0) { throw "az $($Arguments[0..2] -join ' ') failed with exit code $LASTEXITCODE" }
    $result
}

function Get-PlainKey {
    if ($SmokeApiKey) { return [System.Net.NetworkCredential]::new('', $SmokeApiKey).Password }
    if ($env:EVALPLANE_SMOKE_API_KEY) { return $env:EVALPLANE_SMOKE_API_KEY }
    throw 'Smoke API key required: pass -SmokeApiKey or set EVALPLANE_SMOKE_API_KEY (an ep_live_ key for a smoke project).'
}

function Wait-Ready([string] $Base, [int] $Attempts = 30) {
    for ($i = 0; $i -lt $Attempts; $i++) {
        try {
            $r = Invoke-RestMethod -Uri "$Base/health/ready" -TimeoutSec 10
            if (-not $r.status -or $r.status -eq 'ready' -or $r.status -eq 'ok') { return }
        } catch { }
        Start-Sleep -Seconds 5
    }
    throw "Readiness never passed at $Base"
}

function Test-Smoke([string] $Base) {
    Wait-Ready $Base
    if (-not $SmokeApiKey -and -not $env:EVALPLANE_SMOKE_API_KEY -and -not $previous) {
        Write-Warning 'First deployment without a smoke key: readiness only. Bootstrap a project and re-run to verify auth.'
        return
    }
    $key = Get-PlainKey
    $me = Invoke-RestMethod -Uri "$Base/v1/projects/me" -Headers @{ Authorization = "Bearer $key" } -TimeoutSec 15
    if (-not $me) { throw 'Authenticated /v1/projects/me returned nothing' }
    try {
        Invoke-RestMethod -Uri "$Base/v1/projects/me" -TimeoutSec 15 | Out-Null
        throw 'Unauthenticated /v1/projects/me unexpectedly succeeded'
    } catch {
        if (-not $_.Exception.Response -or [int]$_.Exception.Response.StatusCode -ne 401) { throw }
    }
    Write-Host "smoke OK: $Base"
}

function Set-Traffic([hashtable] $Weights) {
    # @() keeps a single pair an array; splatting a bare string would pass it one character per argument.
    $pairs = @($Weights.GetEnumerator() | ForEach-Object { "$($_.Key)=$($_.Value)" })
    Invoke-Azure containerapp ingress traffic set -g $ResourceGroup -n $ApiName --revision-weight @pairs --output none
}

function Invoke-Rollback([string] $Previous, [string] $New) {
    Write-Warning "Rolling back: 100% -> $Previous"
    Set-Traffic @{ $Previous = 100 }
    if ($New) { Invoke-AzQuiet containerapp revision deactivate -g $ResourceGroup -n $ApiName --revision $New --output none }
}

function Write-Output-Var([string] $Name, [string] $Value) {
    if ($env:GITHUB_OUTPUT) { "$Name=$Value" | Out-File -FilePath $env:GITHUB_OUTPUT -Append -Encoding utf8 }
}

if ($Rollback) {
    if (-not $PreviousRevision) { throw '-PreviousRevision is required with -Rollback' }
    Invoke-Rollback $PreviousRevision $NewRevision
    Test-Smoke ("https://" + (Invoke-Azure containerapp show -g $ResourceGroup -n $ApiName --query properties.configuration.ingress.fqdn -o tsv))
    return
}

# 1. Foundation outputs
$foundation = Invoke-Azure deployment group show -g $ResourceGroup -n $FoundationDeployment --output json | ConvertFrom-Json
if ($foundation.properties.provisioningState -ne 'Succeeded') { throw 'Foundation deployment is not in Succeeded state' }
$o = $foundation.properties.outputs
$acr = $o.registryName.value
$loginServer = $o.registryLoginServer.value

# 2. Build + push (ACR Tasks builds remotely: no local Docker needed)
if (-not $Image) {
    if ($SkipBuild) { throw '-SkipBuild requires -Image' }
    $root = Split-Path $PSScriptRoot -Parent
    Invoke-Azure acr build --registry $acr --image "evalplane:$Tag" --file (Join-Path $root 'Dockerfile') $root --no-logs --output none
    $digest = Invoke-Azure acr repository show --name $acr --image "evalplane:$Tag" --query digest --output tsv
    $Image = "$loginServer/evalplane@$digest"
}
if ($Image -notmatch '@sha256:[a-f0-9]{64}$') { throw 'An immutable image digest (@sha256:...) is required' }
if (-not $Image.StartsWith("$loginServer/", [StringComparison]::OrdinalIgnoreCase)) { throw 'Image must live in the foundation registry' }
Write-Host "image: $Image"

# 3. Migrations (one-shot job, must finish before any new code serves traffic)
Invoke-Azure deployment group create -g $ResourceGroup -n "$JobName-release" `
    --template-file (Join-Path $PSScriptRoot 'migration-job.bicep') `
    --parameters "environmentId=$($o.environmentId.value)" "identityId=$($o.identityId.value)" `
    "registryServer=$loginServer" "image=$Image" "vaultName=$($o.vaultName.value)" "jobName=$JobName" --output none
$execution = Invoke-Azure containerapp job start -g $ResourceGroup -n $JobName --query name --output tsv
$done = $false
for ($i = 0; $i -lt 120; $i++) {
    $status = Invoke-Azure containerapp job execution show -g $ResourceGroup -n $JobName --job-execution-name $execution --query properties.status --output tsv
    if ($status -eq 'Succeeded') { $done = $true; break }
    if ($status -in @('Failed', 'Stopped', 'Degraded')) {
        Invoke-AzQuiet containerapp job logs show -g $ResourceGroup -n $JobName --execution $execution --container migrate --format text 2>$null
        throw "Migration ended with status $status"
    }
    Start-Sleep -Seconds 5
}
if (-not $done) { throw "Timed out waiting for migration $execution" }

# 4. Current production revision (the one holding 100% traffic)
$script:previous = ''
$exists = Invoke-AzQuiet containerapp show -g $ResourceGroup -n $ApiName --query name -o tsv
if ($LASTEXITCODE -eq 0 -and $exists) {
    $previous = (Invoke-Azure containerapp ingress traffic show -g $ResourceGroup -n $ApiName --query "[?weight==``100``].revisionName | [0]" -o tsv)
    if (-not $previous) {
        $previous = (Invoke-Azure containerapp show -g $ResourceGroup -n $ApiName --query properties.latestReadyRevisionName -o tsv)
    }
}
$suffix = ('r' + (Get-Date -Format 'MMddHHmmss'))
Write-Host "previous revision: '$previous' new suffix: $suffix"

# 5. Deploy the new revision at 0% traffic
$aiConn = $o.appInsightsConnectionString.value
$deployArgs = @(
    "environmentId=$($o.environmentId.value)", "identityId=$($o.identityId.value)", "identityClientId=$($o.identityClientId.value)",
    "registryServer=$loginServer", "image=$Image", "vaultName=$($o.vaultName.value)", "appPrefix=$AppPrefix", "envName=$Environment",
    "revisionSuffix=$suffix", "previousRevision=$previous",
    "apiMinReplicas=$($scale.apiMin)", "apiMaxReplicas=$($scale.apiMax)", "workerMinReplicas=$($scale.workerMin)", "workerMaxReplicas=$($scale.workerMax)",
    "azureOpenAiEndpoint=$AzureOpenAiEndpoint", "azureOpenAiDefaultDeployment=$AzureOpenAiDefaultDeployment",
    "azureOpenAiModel=$AzureOpenAiModel", "azureOpenAiRpm=$AzureOpenAiRpm", "azureOpenAiTpm=$AzureOpenAiTpm", "azureOpenAiPricePer1M=$AzureOpenAiPricePer1M", "keyDefaultTtlDays=$KeyDefaultTtlDays", "defaultSpendCapUsd=$DefaultSpendCapUsd",
    "azureOpenAiKeyEnabled=$($AzureOpenAiKeyInVault.IsPresent.ToString().ToLowerInvariant())",
    "otelIngestKeyEnabled=$($OtelIngestKeyInVault.IsPresent.ToString().ToLowerInvariant())",
    "appInsightsConnectionString=$aiConn", "allowedIpRanges=$(ConvertTo-Json -InputObject @($AllowedIpRanges) -Compress)"
)
# An empty value must not override the bicep default (an explicit '' would), so pass it only when set.
if ($AzureOpenAiEmbeddingDeployment) { $deployArgs += "azureOpenAiEmbeddingDeployment=$AzureOpenAiEmbeddingDeployment" }
$out = Invoke-Azure deployment group create -g $ResourceGroup -n "$AppPrefix-release" `
    --template-file (Join-Path $PSScriptRoot 'app.bicep') --parameters @deployArgs --query properties.outputs --output json | ConvertFrom-Json
$base = $out.baseUrl.value
$newRevision = $out.latestRevisionName.value
$revisionUrl = "https://$($out.latestRevisionFqdn.value)"
Write-Output-Var 'base_url' $base
Write-Output-Var 'new_revision' $newRevision
Write-Output-Var 'previous_revision' $previous
Write-Output-Var 'image' $Image

try {
    # 6. Smoke the new revision directly, before it receives any user traffic
    Test-Smoke $revisionUrl

    if (-not $previous) {
        Write-Host 'First deployment: no previous revision, traffic goes to the latest revision.'
    } else {
        # 7. Progressive shift with bake and health checks
        foreach ($pct in $TrafficSteps) {
            Write-Host "shifting $pct% to $newRevision"
            if ($pct -ge 100) { Set-Traffic @{ $newRevision = 100 } }
            else { Set-Traffic @{ $newRevision = $pct; $previous = (100 - $pct) } }
            $deadline = (Get-Date).AddSeconds($BakeSeconds)
            do {
                Test-Smoke $base
                Start-Sleep -Seconds ([Math]::Min(15, [Math]::Max(1, ($deadline - (Get-Date)).TotalSeconds)))
            } while ((Get-Date) -lt $deadline)
        }
    }
} catch {
    Write-Warning "Release failed: $($_.Exception.Message)"
    if ($previous) { Invoke-Rollback $previous $newRevision }
    throw
}

# 8. Retire revisions older than the rollback target
$revisions = Invoke-Azure containerapp revision list -g $ResourceGroup -n $ApiName --query "[?properties.active].name" -o tsv
foreach ($r in $revisions) {
    if ($r -and $r -ne $newRevision -and $r -ne $previous) {
        Invoke-AzQuiet containerapp revision deactivate -g $ResourceGroup -n $ApiName --revision $r --output none
    }
}

if ($DeployMonitoring) {
    Invoke-Azure deployment group create -g $ResourceGroup -n "$AppPrefix-monitoring" `
        --template-file (Join-Path $PSScriptRoot 'monitoring.bicep') `
        --parameters "appPrefix=$AppPrefix" "postgresName=$($o.postgresName.value)" "logAnalyticsId=$($o.logAnalyticsId.value)" `
        "appInsightsId=$($o.appInsightsId.value)" "alertEmail=$AlertEmail" --output none
}

Write-Host "released $newRevision at $base (rollback target: '$previous')"
$base
