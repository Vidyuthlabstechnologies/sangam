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
       SARVAM_API_KEY reuses the main backend's Sarvam secret.
    3. Creates a service account that can read only these secrets.
    4. Builds call_engine/Dockerfile with backend/ as the build context (so the
       image holds call_engine/ and agent_brain/) and deploys the service.
    5. Points CALL_ENGINE_PUBLIC_URL at the service's own URL, BACKEND_URL at
       the main backend, and checks /health.

  Without Plivo details the service still deploys; /health reports what is
  missing and POST /calls answers 503.

  The last line printed is always SERVICE_URL=<url> (the candidate URL with
  -NoTraffic; empty with -DryRun).

.PARAMETER Stage
  production (default) or staging. Staging deploys sangam-call-engine-staging
  with its own service account and its own secrets, all named
  sangam-staging-* (sangam-staging-call-engine-secret is generated fresh),
  and sets USE_FIXTURES=true.

.PARAMETER BackendUrl
  The main backend's Cloud Run URL, set as BACKEND_URL. Left out, it is looked
  up from the stage's backend service (sangam-backend or sangam-backend-staging).

.PARAMETER NoTraffic
  When the service already exists, deploy the new revision with no traffic and
  the tag "candidate", and print the candidate's URL. A first deploy (no
  service yet) takes traffic as usual.

.PARAMETER NonInteractive
  Never prompt. A missing required secret stops the script with its name;
  the optional Plivo secrets are skipped.

.PARAMETER VobizFromNumber
  A Vobiz number on the main account, digits only, for calls that are not from
  a business's own number. Optional.

.PARAMETER PlivoFromNumber
  Your Plivo India number in E.164 without '+', e.g. 918012345678.

.PARAMETER LinesFile
  Optional JSON file naming the agent that answers each of your Plivo lines,
  e.g. { "918012345678": { "business": "...", "language": "hi",
  "instructions": "..." } }. Stored as secret sangam-call-engine-lines
  (sangam-staging-call-engine-lines on staging) and read as CALL_ENGINE_LINES.
  A business forwards its existing number to its line; see
  backend/call_engine/README.md.

.PARAMETER DryRun
  Print every step without creating anything or asking for secrets.

.EXAMPLE
  ./deploy/cloudrun/deploy-call-engine.ps1 -DryRun
  ./deploy/cloudrun/deploy-call-engine.ps1 -PlivoFromNumber 918012345678
  ./deploy/cloudrun/deploy-call-engine.ps1 -Stage staging -NonInteractive -NoTraffic
#>
#requires -Version 7
[CmdletBinding()]
param(
    [string]$ProjectId = 'vidyuthlabs-514315',
    [string]$Region = 'asia-south1',
    [ValidateSet('staging', 'production')][string]$Stage = 'production',
    # Left empty, both follow the stage (see below).
    [string]$Service = '',
    [string]$RuntimeAccountName = '',
    [string]$BackendUrl = '',
    [ValidatePattern('^(\d{10,15})?$')][string]$PlivoFromNumber = '',
    [ValidatePattern('^(\d{10,15})?$')][string]$VobizFromNumber = '',
    [ValidateRange(1, 20)][int]$MaxActiveCalls = 4,
    [string]$LinesFile = '',
    [switch]$NoTraffic,
    [switch]$NonInteractive,
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$RepoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$BackendDir = Join-Path $RepoRoot 'backend'
$BuildConfig = Join-Path $BackendDir 'call_engine/cloudbuild.yaml'
$BrainInit = Join-Path $BackendDir 'agent_brain/__init__.py'

$IsStaging = $Stage -eq 'staging'
if (-not $Service) { $Service = if ($IsStaging) { 'sangam-call-engine-staging' } else { 'sangam-call-engine' } }
if (-not $RuntimeAccountName) { $RuntimeAccountName = if ($IsStaging) { 'sangam-call-engine-stg-run' } else { 'sangam-call-engine-run' } }
# Must match the service names in deploy.ps1 (production: sangam-backend).
$BackendService = if ($IsStaging) { 'sangam-backend-staging' } else { 'sangam-backend' }
# Every secret is sangam-<name> in production and sangam-staging-<name> on staging.
$SecretPrefix = if ($IsStaging) { 'sangam-staging-' } else { 'sangam-' }
# The backend reads the same CALL_ENGINE_SECRET under this name; keep it in step.
$EngineSecret = "${SecretPrefix}call-engine-secret"
$SarvamSecret = "${SecretPrefix}sarvam-api-key"
$LinesSecret = "${SecretPrefix}call-engine-lines"
$PlivoSecrets = [ordered]@{
    'PLIVO_AUTH_ID' = "${SecretPrefix}plivo-auth-id"
    'PLIVO_AUTH_TOKEN' = "${SecretPrefix}plivo-auth-token"
}
$VobizSecrets = [ordered]@{
    'VOBIZ_AUTH_ID' = "${SecretPrefix}vobiz-auth-id"
    'VOBIZ_AUTH_TOKEN' = "${SecretPrefix}vobiz-auth-token"
}
$ArtifactRepo = 'cloud-run-source-deploy'
$ApiServices = 'run.googleapis.com', 'cloudbuild.googleapis.com', 'artifactregistry.googleapis.com',
    'secretmanager.googleapis.com'
# Prompts only when someone can answer them.
$CanPrompt = -not $NonInteractive -and -not $DryRun -and -not [Console]::IsInputRedirected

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

function Test-Service([string]$Name) {
    if ($DryRun) { return $false }
    gcloud run services describe $Name --project $ProjectId --region $Region *> $null
    return $LASTEXITCODE -eq 0
}

function Get-ServiceUrl([string]$Name) {
    $value = gcloud run services describe $Name --project $ProjectId --region $Region --format='value(status.url)' 2>$null
    if ($LASTEXITCODE -ne 0) { return '' }
    return "$value".Trim()
}

# URL of the traffic entry tagged $Tag (gcloud run deploy --tag), or ''.
function Get-TagUrl([string]$Name, [string]$Tag) {
    $json = gcloud run services describe $Name --project $ProjectId --region $Region --format=json
    if ($LASTEXITCODE -ne 0) { throw "Could not describe $Name." }
    $svc = ($json -join "`n") | ConvertFrom-Json
    foreach ($entry in @($svc.status.traffic)) {
        $props = $entry.PSObject.Properties
        if ($props['tag'] -and $entry.tag -eq $Tag -and $props['url']) { return "$($entry.url)".Trim() }
    }
    return ''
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

# Asks for a missing secret (hidden) and stores it. Returns whether it exists now.
function Request-Secret([string]$Name, [string]$Prompt) {
    if (Test-Secret $Name) { return $true }
    if (-not $CanPrompt) { return $false }
    $typed = ConvertFrom-Secure (Read-Host "  $Prompt" -AsSecureString)
    if (-not $typed.Trim()) { return $false }
    Set-SecretValue $Name $typed.Trim()
    $typed = $null
    Write-Host "  stored $Name"
    return $true
}

Step "Stage $Stage, service $Service, project $ProjectId, region $Region"
if (-not (Test-Path -LiteralPath $BrainInit)) {
    throw "backend/agent_brain/__init__.py is missing. The call engine image is built with backend/agent_brain; add that package before deploying."
}
if (-not (Test-Path -LiteralPath $BuildConfig)) { throw "backend/call_engine/cloudbuild.yaml is missing." }
if ($BackendUrl -and $BackendUrl -notmatch '^https://[A-Za-z0-9.-]+(:\d+)?/?$') {
    throw '-BackendUrl must be an https:// origin such as https://sangam-backend-xxxx.asia-south1.run.app'
}
Invoke-Cloud 'gcloud services enable' { gcloud services enable @ApiServices --project $ProjectId }

Step 'Storing secrets in Secret Manager'
if ($DryRun) {
    Write-Host "  ${EngineSecret}: would generate if missing"
} elseif (-not (Test-Secret $EngineSecret)) {
    Set-SecretValue $EngineSecret (New-RandomToken)
    Write-Host "  generated $EngineSecret"
}
if ($DryRun) {
    Write-Host "  ${SarvamSecret}: required; would stop if missing"
} elseif (-not (Request-Secret $SarvamSecret "SARVAM_API_KEY for $Stage (Sarvam dashboard > API keys; hidden)")) {
    throw "Required secret $SarvamSecret is missing. Run deploy.ps1 for the main backend first, or create it."
}
$secretRefs = "CALL_ENGINE_SECRET=${EngineSecret}:latest,SARVAM_API_KEY=${SarvamSecret}:latest"
$readable = @($EngineSecret, $SarvamSecret)
foreach ($envName in $PlivoSecrets.Keys) {
    $name = $PlivoSecrets[$envName]
    if ($DryRun) { Write-Host "  ${name}: optional; would prompt for $envName if missing and allowed"; continue }
    if (Request-Secret $name "$envName (Plivo console > Overview; Enter to skip)") {
        $secretRefs += ",$envName=${name}:latest"
        $readable += $name
    } else {
        Write-Host "  $name not set; the engine deploys without $envName"
    }
}

$vobizReady = 0
foreach ($envName in $VobizSecrets.Keys) {
    $name = $VobizSecrets[$envName]
    if ($DryRun) { Write-Host "  ${name}: optional; would prompt for $envName if missing and allowed"; continue }
    if (Request-Secret $name "$envName (Vobiz console, API credentials; Enter to skip)") {
        $secretRefs += ",$envName=${name}:latest"
        $readable += $name
        $vobizReady++
    } else {
        Write-Host "  $name not set; the engine deploys without $envName"
    }
}

if ($LinesFile) {
    $linesJson = Get-Content -Raw -Path $LinesFile
    if (-not "$linesJson".Trim()) { throw "$LinesFile is empty." }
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
            gcloud iam service-accounts create $RuntimeAccountName --display-name "Sangam call engine ($Stage)" --project $ProjectId
        }
        Start-Sleep -Seconds 15  # let IAM see the new account before binding it
    }
}
foreach ($name in $readable) {
    Invoke-Cloud "secretAccessor on $name" {
        gcloud secrets add-iam-policy-binding $name --member "serviceAccount:$runtimeEmail" `
            --role roles/secretmanager.secretAccessor --project $ProjectId *> $null
    }
}

Step 'Building the image (backend/ as context: call_engine + agent_brain)'
$projectNumber = if ($DryRun) { '<PROJECT_NUMBER>' } else { gcloud projects describe $ProjectId --format='value(projectNumber)' }
$buildAccount = "serviceAccount:$projectNumber-compute@developer.gserviceaccount.com"
Invoke-Cloud 'roles/run.builder for the build account' {
    gcloud projects add-iam-policy-binding $ProjectId --member $buildAccount --role roles/run.builder --condition=None *> $null
}
if (-not $DryRun) {
    gcloud artifacts repositories describe $ArtifactRepo --location $Region --project $ProjectId *> $null
    if ($LASTEXITCODE -ne 0) {
        Invoke-Cloud "create Artifact Registry repository $ArtifactRepo" {
            gcloud artifacts repositories create $ArtifactRepo --repository-format docker --location $Region `
                --description 'Cloud Run images' --project $ProjectId
        }
    }
}
$imageTag = (Get-Date).ToUniversalTime().ToString('yyyyMMdd-HHmmss')
$image = "$Region-docker.pkg.dev/$ProjectId/$ArtifactRepo/${Service}:$imageTag"
Invoke-Cloud "gcloud builds submit backend --config backend/call_engine/cloudbuild.yaml ($image)" {
    gcloud builds submit $BackendDir --config $BuildConfig --substitutions "_IMAGE=$image" `
        --project $ProjectId --region $Region
}

Step "Deploying $Service"
$exists = Test-Service $Service
# The engine signs Plivo callback URLs with its own URL, which is fixed once the
# service exists. A candidate keeps the live URL so promoting it changes nothing.
$serviceUrl = if ($exists) { Get-ServiceUrl $Service } else { '' }
if (-not $BackendUrl -and -not $DryRun) {
    $BackendUrl = Get-ServiceUrl $BackendService
    if ($BackendUrl) { Write-Host "  BACKEND_URL from ${BackendService}: $BackendUrl" }
    else { Write-Warning "$BackendService not found; BACKEND_URL stays as it is. Pass -BackendUrl or deploy the backend first." }
} elseif ($DryRun -and -not $BackendUrl) {
    Write-Host "  would look up BACKEND_URL from $BackendService"
}
$useFixtures = if ($IsStaging) { 'true' } else { 'false' }
$envVars = "CALL_ENGINE_MAX_ACTIVE_CALLS=$MaxActiveCalls,USE_FIXTURES=$useFixtures"
if ($PlivoFromNumber) { $envVars += ",PLIVO_FROM_NUMBER=$PlivoFromNumber" }
if ($VobizFromNumber) { $envVars += ",VOBIZ_FROM_NUMBER=$VobizFromNumber" }
# Without a Plivo number, calls that are not from a business's own number go on Vobiz.
if ($vobizReady -eq 2 -and -not $PlivoFromNumber) { $envVars += ',CALL_ENGINE_CARRIER=vobiz' }
if ($BackendUrl) { $envVars += ",BACKEND_URL=$($BackendUrl.TrimEnd('/'))" }
if ($serviceUrl) { $envVars += ",CALL_ENGINE_PUBLIC_URL=$serviceUrl" }
$trafficArgs = @()
if ($NoTraffic -and $exists) {
    $trafficArgs = @('--no-traffic', '--tag', 'candidate')
} elseif ($NoTraffic -and $DryRun) {
    Write-Host "  would add --no-traffic --tag candidate if $Service exists"
} elseif ($NoTraffic) {
    Write-Host "  $Service does not exist yet; first deploy takes traffic (-NoTraffic ignored)"
}
# --max-instances 1: calls live in memory until they move to the main database.
# --concurrency 20: open call sockets plus Plivo webhooks; the app caps calls itself.
Invoke-Cloud "gcloud run deploy $Service --image $image $($trafficArgs -join ' ')" {
    gcloud run deploy $Service --image $image --project $ProjectId --region $Region `
        --allow-unauthenticated --min-instances 0 --max-instances 1 --concurrency 20 `
        --cpu 1 --memory 1Gi --timeout 3600 --cpu-boost `
        --service-account $runtimeEmail --update-env-vars $envVars --update-secrets $secretRefs @trafficArgs
}

Step 'Pointing the engine at its own URL and checking it'
$finalUrl = ''
if (-not $DryRun) {
    if (-not $serviceUrl) {
        # First deploy: the URL is known only now.
        $serviceUrl = Get-ServiceUrl $Service
        Invoke-Cloud 'set CALL_ENGINE_PUBLIC_URL' {
            gcloud run services update $Service --project $ProjectId --region $Region `
                --update-env-vars "CALL_ENGINE_PUBLIC_URL=$serviceUrl" *> $null
        }
    }
    $finalUrl = $serviceUrl
    if ($trafficArgs) {
        $finalUrl = Get-TagUrl $Service 'candidate'
        if (-not $finalUrl) { throw "Deployed with --tag candidate but found no candidate URL on $Service." }
        Write-Host "  candidate (no traffic): $finalUrl"
    }
    $health = Invoke-RestMethod -Uri "$finalUrl/health" -TimeoutSec 90
    Write-Host "  $finalUrl/health ready=$($health.ready) missing=$($health.missing -join ', ')"
    $probe = Invoke-WebRequest -Uri "$finalUrl/plivo/inbound" -Method Post -Body @{ To = '0' } `
        -UseBasicParsing -SkipHttpErrorCheck -TimeoutSec 60
    if ($probe.StatusCode -ne 403) { throw "Unsigned POST /plivo/inbound answered $($probe.StatusCode), expected 403." }
    Write-Host '  unsigned POST /plivo/inbound -> 403 (signature check on)'
    Write-Host '  For incoming calls, in the Plivo console create an Application with'
    Write-Host "    Answer URL  $serviceUrl/plivo/inbound  (POST)"
    Write-Host "    Hangup URL  $serviceUrl/plivo/inbound/hangup  (POST)"
    Write-Host '  and assign your number to it.'
} else {
    Write-Host '  would set CALL_ENGINE_PUBLIC_URL on a first deploy, check /health and an unsigned POST /plivo/inbound (403)'
}
Write-Host 'Done.' -ForegroundColor Green
Write-Output "SERVICE_URL=$finalUrl"
