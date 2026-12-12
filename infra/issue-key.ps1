<#
.SYNOPSIS
  Operator tool: create a project for a client or tester and issue its first admin API key.
.DESCRIPTION
  Reads `bootstrap-token` from Key Vault, calls POST /v1/projects, and handles the one-time key safely: the full
  key and the token are never printed. The key goes to -OutFile if given, otherwise to the clipboard.
  Send it to the tester through a password manager share, not email or chat. See docs/GETTING_ACCESS.md.

  -SpendCapUsd is sent as settings.spend_cap_usd_monthly (takes effect once the spend-cap feature is deployed;
  older servers store it and ignore it). -ExpiresInDays: the bootstrap endpoint has no expiry parameter yet, so
  the key gets the server default TTL; the script warns instead of calling an API that does not exist.
.EXAMPLE
  ./issue-key.ps1 -ApiUrl https://evalplane-prod-api.example.azurecontainerapps.io -ProjectName "Acme pilot" -SpendCapUsd 50
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $ApiUrl,
    [Parameter(Mandatory)] [string] $ProjectName,
    [string] $VaultName = 'kv-ep-prod-cdtaoy7au2gda',
    [int] $ExpiresInDays,
    [double] $SpendCapUsd,
    [string] $OutFile
)

$ErrorActionPreference = 'Stop'
$env:AZURE_CORE_ONLY_SHOW_ERRORS = 'true'
$base = $ApiUrl.TrimEnd('/')
if ($base -notmatch '^https?://') { $base = "https://$base" }

$settings = @{}
if ($PSBoundParameters.ContainsKey('SpendCapUsd')) {
    if ($SpendCapUsd -le 0) { throw '-SpendCapUsd must be greater than 0' }
    $settings['spend_cap_usd_monthly'] = $SpendCapUsd
}
if ($PSBoundParameters.ContainsKey('ExpiresInDays')) {
    if ($ExpiresInDays -le 0) { throw '-ExpiresInDays must be greater than 0' }
    Write-Warning 'POST /v1/projects has no expiry parameter yet: the bootstrap key uses the server default TTL (key expiry is pending). -ExpiresInDays was NOT applied.'
}

$token = & az keyvault secret show --vault-name $VaultName -n bootstrap-token --query value -o tsv
if ($LASTEXITCODE -ne 0 -or -not $token) { throw "Could not read bootstrap-token from $VaultName (az login, and Key Vault Secrets User/Officer needed)" }
$token = "$token".Trim()

$body = ConvertTo-Json -InputObject @{ name = $ProjectName; settings = $settings } -Depth 5 -Compress
try {
    $r = Invoke-RestMethod -Method Post -Uri "$base/v1/projects" -ContentType 'application/json' `
        -Headers @{ Authorization = "Bearer $token" } -Body $body -TimeoutSec 30
} finally {
    $token = $null
}
$key = [string]$r.api_key
if (-not $key) { throw 'Response had no api_key' }

if ($OutFile) {
    [System.IO.File]::WriteAllText($OutFile, $key, (New-Object System.Text.UTF8Encoding($false)))
    $where = "written to $OutFile (delete it after sharing)"
} else {
    Set-Clipboard -Value $key
    $where = 'copied to the clipboard (paste it into the password manager share, then clear the clipboard)'
}
$prefix = $key.Substring(0, [Math]::Min(12, $key.Length))

Write-Host "project:  $($r.project.id)  ($ProjectName)"
Write-Host "key id:   $($r.key_id)"
Write-Host "prefix:   $prefix..."
Write-Host "full key: $where. It is shown once and cannot be retrieved again."
$key = $null
