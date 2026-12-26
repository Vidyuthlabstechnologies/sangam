<#
.SYNOPSIS
  Deploy our own call engine (backend/call_engine) to Cloud Run in Mumbai.

.DESCRIPTION
  RUN THIS YOURSELF, after you have agreed to spend cloud credits on it.
  Nothing secret is echoed.

  Cheapest set-up for low volume, no GPU:
    - Cloud Run, request-based billing: billed only while a call or webhook is
      open, nothing when idle (--min-instances 0).
    - 1 vCPU / 1 GiB, one instance (calls are kept in memory for now), up to
      CALL_ENGINE_MAX_ACTIVE_CALLS calls at once (default 4). A simulated call
      used about 0.2 vCPU and 220 MB.
    - --timeout 3600 so a call's WebSocket is not cut at Cloud Run's default 5 min.

  Steps:
    1. Enables Cloud Run, Cloud Build, Artifact Registry and Secret Manager.
    2. Stores secrets in Secret Manager (India only): a generated
       CALL_ENGINE_SECRET, and the Plivo Auth ID / Auth Token if you type them.
       SARVAM_API_KEY reuses the main backend's secret sangam-sarvam-api-key.
    3. Creates a service account that can read only these secrets.
    4. Builds from backend/call_engine and deploys sangam-call-engine.
    5. Sets CALL_ENGINE_PUBLIC_URL to the service's own URL and checks /health.

  Without Plivo details the service still deploys; /health reports what is
  missing and POST /calls answers 503.

.PARAMETER PlivoFromNumber
  Your Plivo India number in E.164 without '+', e.g. 918012345678.

.PARAMETER LinesFile
  Optional JSON file naming the agent that answers each of your Plivo lines,
  e.g. { "918012345678": { "business": "...", "language": "hi",
  "instructions": "..." } }. Stored as secret sangam-call-engine-lines and
  read as CALL_ENGINE_LINES. A business forwards its existing number to its
  line; see backend/call_engine/README.md.

.PARAMETER DryRun
  Print every step without creating anything or asking for secrets.

.EXAMPLE
  ./deploy/cloudrun/deploy-call-engine.ps1 -DryRun
  ./deploy/cloudrun/deploy-call-engine.ps1 -PlivoFromNumber 918012345678
#>
param(
    [string]$ProjectId = 'vidyuthlabs-514315',
    [string]$Region = 'asia-south1',
    [string]$Service = 'sangam-call-engine',
    [string]$RuntimeAccountName = 'sangam-call-engine-run',
    [string]$PlivoFromNumber = '',
    [ValidateRange(1, 20)][int]$MaxActiveCalls = 4,
    [string]$LinesFile = '',
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$RepoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$Source = Join-Path $RepoRoot 'backend/call_engine'
$EngineSecret = 'sangam-call-engine-secret'
$SarvamSecret = 'sangam-sarvam-api-key'
$LinesSecret = 'sangam-call-engine-lines'
$PlivoSecrets = [ordered]@{
    'PLIVO_AUTH_ID' = 'sangam-plivo-auth-id'
    'PLIVO_AUTH_TOKEN' = 'sangam-plivo-auth-token'
}
$ApiServices = 'run.googleapis.com', 'cloudbuild.googleapis.com', 'artifactregistry.googleapis.com',
    'secretmanager.googleapis.com'

function Step([string]$Title) { Write-Host "==> $Title" -ForegroundColor Cyan }

function Invoke-Cloud([string]$Label, [scriptblock]$Block) {
    Write-Host "  $Label"
    if ($DryRun) { return }
    & $Block
    if ($LASTEXITCODE -ne 0) { throw "$Label failed (exit $LASTEXITCODE)." }
}

function Test-Secret([string]$Name) {
    if ($DryRun) { return $false }
    gcloud secrets describe $Name --project $ProjectId *> $null
    return $LASTEXITCODE -eq 0
}

function New-RandomToken {
    $bytes = New-Object byte[] 48
    [Security.Cryptography.RandomNumberGenerator]::Fill($bytes)
    return [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
}

function ConvertFrom-Secure([securestring]$Secure) {
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToGlobalAllocUnicode($Secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringUni($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeGlobalAllocUnicode($ptr) }
}

function Set-SecretValue([string]$Name, [string]$Value) {
    $dir = Join-Path ([IO.Path]::GetTempPath()) ('sangam-' + [Guid]::NewGuid().ToString('N'))
    $file = Join-Path $dir 'value'
    New-Item -ItemType Directory -Path $dir | Out-Null
    try {
        [IO.File]::WriteAllText($file, $Value, [Text.UTF8Encoding]::new($false))
        if (Test-Secret $Name) {
            gcloud secrets versions add $Name --data-file=$file --project $ProjectId *> $null
        } else {
            gcloud secrets create $Name --replication-policy=user-managed --locations=$Region --data-file=$file --project $ProjectId *> $null
        }
        if ($LASTEXITCODE -ne 0) { throw "Could not store secret $Name." }
    } finally {
        [IO.File]::WriteAllBytes($file, (New-Object byte[] 256))
        Remove-Item -Recurse -Force $dir
    }
}

Step "Project $ProjectId, region $Region"
Invoke-Cloud 'gcloud services enable' { gcloud services enable @ApiServices --project $ProjectId }

Step 'Storing secrets in Secret Manager'
if ($DryRun) {
    Write-Host "  ${EngineSecret}: would generate if missing"
} elseif (-not (Test-Secret $EngineSecret)) {
    Set-SecretValue $EngineSecret (New-RandomToken)
    Write-Host "  generated $EngineSecret"
}
if (-not $DryRun -and -not (Test-Secret $SarvamSecret)) {
    throw "$SarvamSecret is missing. Run deploy.ps1 for the main backend first, or create it."
}
$secretRefs = "CALL_ENGINE_SECRET=${EngineSecret}:latest,SARVAM_API_KEY=${SarvamSecret}:latest"
$readable = @($EngineSecret, $SarvamSecret)
foreach ($envName in $PlivoSecrets.Keys) {
    $name = $PlivoSecrets[$envName]
    if ($DryRun) { Write-Host "  ${name}: would prompt for $envName if missing"; continue }
    if (-not (Test-Secret $name)) {
        $typed = ConvertFrom-Secure (Read-Host "  $envName (Plivo console > Overview; Enter to skip)" -AsSecureString)
        if ($typed.Trim()) { Set-SecretValue $name $typed.Trim(); Write-Host "  stored $name" }
    }
    if (Test-Secret $name) { $secretRefs += ",$envName=${name}:latest"; $readable += $name }
}

if ($LinesFile) {
    $linesJson = Get-Content -Raw -Path $LinesFile
    $null = $linesJson | ConvertFrom-Json   # fail early on a typo
    if ($DryRun) { Write-Host "  ${LinesSecret}: would store $LinesFile" }
    else { Set-SecretValue $LinesSecret $linesJson; Write-Host "  stored $LinesSecret" }
}
if (($DryRun -and $LinesFile) -or (-not $DryRun -and (Test-Secret $LinesSecret))) {
    $secretRefs += ",CALL_ENGINE_LINES=${LinesSecret}:latest"
    $readable += $LinesSecret
}

Step 'Service account that can read only these secrets'
$runtimeEmail = "$RuntimeAccountName@$ProjectId.iam.gserviceaccount.com"
if (-not $DryRun) {
    gcloud iam service-accounts describe $runtimeEmail --project $ProjectId *> $null
    if ($LASTEXITCODE -ne 0) {
        Invoke-Cloud "create $runtimeEmail" {
            gcloud iam service-accounts create $RuntimeAccountName --display-name 'Sangam call engine' --project $ProjectId
        }
    }
}
foreach ($name in $readable) {
    Invoke-Cloud "secretAccessor on $name" {
        gcloud secrets add-iam-policy-binding $name --member "serviceAccount:$runtimeEmail" `
            --role roles/secretmanager.secretAccessor --project $ProjectId *> $null
    }
}

Step 'Building and deploying'
$envVars = "CALL_ENGINE_MAX_ACTIVE_CALLS=$MaxActiveCalls"
if ($PlivoFromNumber) { $envVars += ",PLIVO_FROM_NUMBER=$PlivoFromNumber" }
# --max-instances 1: calls live in memory until they move to the main database.
# --concurrency 20: open call sockets plus Plivo webhooks; the app caps calls itself.
Invoke-Cloud "gcloud run deploy $Service --source backend/call_engine" {
    gcloud run deploy $Service --source $Source --project $ProjectId --region $Region `
        --allow-unauthenticated --min-instances 0 --max-instances 1 --concurrency 20 `
        --cpu 1 --memory 1Gi --timeout 3600 --cpu-boost `
        --service-account $runtimeEmail --update-env-vars $envVars --update-secrets $secretRefs
}

Step 'Pointing the engine at its own URL and checking it'
if (-not $DryRun) {
    $url = gcloud run services describe $Service --project $ProjectId --region $Region --format='value(status.url)'
    Invoke-Cloud 'set CALL_ENGINE_PUBLIC_URL' {
        gcloud run services update $Service --project $ProjectId --region $Region `
            --update-env-vars "CALL_ENGINE_PUBLIC_URL=$url" *> $null
    }
    $health = Invoke-RestMethod -Uri "$url/health" -TimeoutSec 90
    Write-Host "  $url/health ready=$($health.ready) missing=$($health.missing -join ', ')"
    Write-Host '  For incoming calls, in the Plivo console create an Application with'
    Write-Host "    Answer URL  $url/plivo/inbound  (POST)"
    Write-Host "    Hangup URL  $url/plivo/inbound/hangup  (POST)"
    Write-Host '  and assign your number to it.'
}
Write-Host 'Done.' -ForegroundColor Green
