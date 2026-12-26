<#
.SYNOPSIS
  Build the Sangam web app and publish it on Firebase Hosting (project sangamitra-ai).

.DESCRIPTION
  Never prompts. Called by deploy/launch/launch.ps1, or by hand:

    ./deploy/web/deploy-web.ps1 -Stage staging    -BackendUrl https://sangam-api-staging-xxxx.a.run.app
    ./deploy/web/deploy-web.ps1 -Stage production -BackendUrl https://sangam-api-xxxx.a.run.app

  staging    -> a Firebase Hosting preview channel named "staging" (30-day expiry, re-deploy renews it)
  production -> the live site, https://sangamitra-ai.web.app
  production -NoTraffic -> preview channel "candidate"; the launcher promotes it

  The Firebase web config is public (it ships in the page), so it comes from
  environment variables, not Secret Manager: SANGAM_FIREBASE_WEB_API_KEY and
  SANGAM_FIREBASE_WEB_APP_ID (Firebase console > Project settings > Your apps
  > Web app). Firebase CLI auth uses gcloud Application Default Credentials
  or FIREBASE_TOKEN.

  After it deploys: add the printed host to Firebase Authentication >
  Settings > Authorized domains, and to the backend's ALLOW_ORIGINS and
  WEB_APP_URL (the launcher does this).

  The last line printed is SERVICE_URL=<url>.
#>
param(
  [Parameter(Mandatory = $true)][ValidateSet("staging", "production")][string]$Stage,
  [Parameter(Mandatory = $true)][string]$BackendUrl,
  [string]$Project = "sangamitra-ai",
  # Accepted for the launcher; this script never prompts.
  [switch]$NonInteractive,
  # With -Stage production: deploy to the preview channel "candidate" instead
  # of live. The launcher tests it and releases that version on live itself.
  [switch]$NoTraffic,
  [switch]$DryRun
)
$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "../..")

foreach ($name in "SANGAM_FIREBASE_WEB_API_KEY", "SANGAM_FIREBASE_WEB_APP_ID") {
  if (-not [Environment]::GetEnvironmentVariable($name)) { throw "$name is not set" }
}
if ($BackendUrl -notmatch '^https://') { throw "BackendUrl must be https" }

$env:VITE_API_URL = ($BackendUrl.TrimEnd('/')) + "/api/v1"
$env:VITE_FIREBASE_API_KEY = $env:SANGAM_FIREBASE_WEB_API_KEY
$env:VITE_FIREBASE_APP_ID = $env:SANGAM_FIREBASE_WEB_APP_ID
$env:VITE_FIREBASE_PROJECT_ID = $Project
$env:VITE_FIREBASE_AUTH_DOMAIN = "$Project.firebaseapp.com"
if (-not $env:VITE_SUPPORT_EMAIL -and $env:SANGAM_SUPPORT_EMAIL) { $env:VITE_SUPPORT_EMAIL = $env:SANGAM_SUPPORT_EMAIL }

Push-Location (Join-Path $root "web")
try {
  npm ci --no-audit --no-fund
  if ($LASTEXITCODE -ne 0) { throw "npm ci failed" }
  npm run build
  if ($LASTEXITCODE -ne 0) { throw "web build failed" }
} finally { Pop-Location }

Push-Location $root
try {
  $channel = if ($Stage -eq "staging") { "staging" } elseif ($NoTraffic) { "candidate" } else { $null }
  if ($DryRun) {
    Write-Host "DryRun: would deploy web/dist to $Project ($Stage$(if ($channel) { ", channel $channel" }))"
    $url = if ($channel) { "https://$Project--$channel.web.app" } else { "https://$Project.web.app" }
  } elseif (-not $channel) {
    npx --yes firebase-tools@latest deploy --only hosting --project $Project --non-interactive
    if ($LASTEXITCODE -ne 0) { throw "firebase deploy failed" }
    $url = "https://$Project.web.app"
  } else {
    $out = npx --yes firebase-tools@latest hosting:channel:deploy $channel --expires 30d --project $Project --non-interactive --json
    if ($LASTEXITCODE -ne 0) { throw "firebase channel deploy failed" }
    $json = ($out | Out-String) | ConvertFrom-Json
    $url = ($json.result.PSObject.Properties | Select-Object -First 1).Value.url
  }
} finally { Pop-Location }

# Smoke check (free): the page and the sign-up route load and carry the app shell.
foreach ($path in "/", "/signup") {
  if ($DryRun) { break }
  $r = Invoke-WebRequest -Uri ($url + $path) -UseBasicParsing -TimeoutSec 30
  if ($r.StatusCode -ne 200 -or $r.Content -notmatch 'id="root"') { throw "Smoke check failed for $path" }
}
Write-Output "SERVICE_URL=$url"
