<#
.SYNOPSIS
  Deploy the Sangam backend to Cloud Run with a Cloud SQL Postgres, both in Mumbai (asia-south1).

.DESCRIPTION
  RUN THIS YOURSELF in your own terminal. Nothing secret is echoed or put on a
  command line: generated passwords go straight into Secret Manager through a
  short-lived temp file (gcloud --data-file) that is overwritten and deleted.

  In order:
    1. Checks gcloud and gh, and that billing is linked to the project.
    2. Enables Cloud Run, Cloud Build, Artifact Registry, Secret Manager,
       Cloud SQL Admin and Cloud Scheduler.
    3. Creates the Cloud SQL instance, the `sangam` database and the `sangam`
       user if they do not exist (all data stays in India).
    4. Points DATABASE_URL at Cloud SQL. If it still points at Neon, it stops
       and asks you to copy the data first (migrate-neon-to-cloudsql.ps1).
    5. Stores a JWT secret and the campaign scheduler secret, and asks for the
       Sarvam keys while they are missing.
    6. Lets the Cloud Run service account read those secrets and connect to
       Cloud SQL, nothing else.
    7. Builds backend/Dockerfile with Cloud Build and deploys it.
    8. Checks /health, creates the once-a-minute campaign scheduler job, and
       sets the GitHub variable API_BASE_URL.

.PARAMETER Stage
  production (default) or staging. Staging is a separate service
  (sangam-backend-staging), a separate database and user (sangam_staging) on the
  same Cloud SQL instance, its own generated secrets (sangam-staging-...), fixture
  mode (USE_FIXTURES=true, so no paid Sarvam calls), at most one instance, no
  scheduler job and no GitHub variable. The instance must already exist.

.PARAMETER NoTraffic
  On an existing service, deploy the new revision with no traffic and the tag
  `candidate`, so it can be tested at its own URL before launch.ps1 moves
  traffic to it. The last line printed is then the candidate URL.

.PARAMETER NonInteractive
  Never prompt. A missing required key stops the run with its name. launch.ps1
  uses this after it has stored every key itself.

.PARAMETER StagingReserve
  Database connections kept back for the staging service (default 4) when
  sizing production's pools.

.PARAMETER CallEngineUrl
  The call engine's https address (CALL_ENGINE_URL), for "call me" test calls.
  Given once, it stays on the service.

.PARAMETER WebAppUrl
  The web app's https address. Sets WEB_APP_URL (billing return links) and
  ALLOW_ORIGINS (CORS) to it, plus its firebaseapp.com twin for a .web.app host.

.PARAMETER DryRun
  Print every step without creating anything or asking for secrets.

.PARAMETER ProvisionDatabaseOnly
  Stop after step 3 (the instance, database and user exist). Use this before
  migrate-neon-to-cloudsql.ps1.

.PARAMETER FreshDatabase
  Switch DATABASE_URL to an empty Cloud SQL database without copying Neon's
  data. Only for a deployment with nothing worth keeping.

.PARAMETER SqlTier
  Cloud SQL machine. db-f1-micro (shared vCPU, 0.6 GB, about Rs 1,000 a month
  in Mumbai with storage and backups) is the default and fits a pilot of a few
  businesses. Shared-core machines have no Cloud SQL SLA. Move up later with
  `gcloud sql instances patch sangam-pg --tier db-g1-small` (about Rs 2,700)
  or db-custom-1-3840 (about Rs 5,000); a patch restarts the database for a
  minute.

.PARAMETER DbMaxConnections
  max_connections set on the instance (default 40, sized for db-f1-micro). Every Cloud Run
  instance's pool must fit inside it, keeping 10 back for the console and
  migrations.

.PARAMETER HighAvailability
  Regional (two-zone) instance with automatic failover. Doubles the database cost.
  Not available on the shared-core tiers (db-f1-micro, db-g1-small).

.PARAMETER SamvaadOrgId
  Sarvam Voice Agents organization id (from the Samvaad dashboard URL or Settings).
  Given once, it stays on the service; later runs can leave it out.

.PARAMETER SamvaadWorkspaceId
  Sarvam Voice Agents workspace id, same place. Needed with SARVAM_SAMVAAD_API_KEY.

.PARAMETER MinInstances
  Instances kept warm (default 0, which costs nothing while idle). The
  once-a-minute campaign tick from Cloud Scheduler usually keeps an instance
  alive anyway, so cold starts are rare. 1 keeps one always warm for about
  Rs 1,000 to 1,500 a month.

.PARAMETER MaxInstances
  Autoscaling ceiling (default 4). Raise it together with -DbMaxConnections
  (and a larger -SqlTier): each instance opens up to
  (DbMaxConnections - 10) / MaxInstances connections.

.EXAMPLE
  pwsh -File .\deploy\cloudrun\deploy.ps1 -DryRun
  pwsh -File .\deploy\cloudrun\deploy.ps1 -ProvisionDatabaseOnly
  pwsh -File .\deploy\cloudrun\migrate-neon-to-cloudsql.ps1
  pwsh -File .\deploy\cloudrun\deploy.ps1
#>
#requires -Version 7
[CmdletBinding()]
param(
    # Hosting project (has the billing account). Firebase Auth stays in sangamitra-ai;
    # the backend only needs that id to verify tokens (FIREBASE_PROJECT_ID below).
    [string]$ProjectId = 'vidyuthlabs-514315',
    [string]$Region = 'asia-south1',
    [string]$Service = 'sangam-backend',
    [string]$RuntimeAccountName = 'sangam-backend-run',
    [string]$Repo = 'Vidyuthlabstechnologies/sangam',
    [string]$SqlInstance = 'sangam-pg',
    [string]$SqlTier = 'db-f1-micro',
    [ValidateRange(25, 5000)][int]$DbMaxConnections = 40,
    [switch]$HighAvailability,
    [switch]$DryRun,
    [switch]$ProvisionDatabaseOnly,
    [switch]$FreshDatabase,
    # Sarvam Voice Agents (Samvaad) scope. Not secrets; stored as plain env vars.
    [string]$SamvaadOrgId = '',
    [string]$SamvaadWorkspaceId = '',
    # Capacity. One instance served ~200 signed-in requests/s, or 300 live voice
    # calls, in the load test (backend/scripts/load_test.py). See the README.
    [ValidateRange(0, 100)][int]$MinInstances = 0,
    [ValidateRange(1, 100)][int]$MaxInstances = 4,
    [ValidateSet('production', 'staging')][string]$Stage = 'production',
    [switch]$NoTraffic,
    [switch]$NonInteractive,
    [ValidateRange(0, 50)][int]$StagingReserve = 4,
    [string]$CallEngineUrl = '',
    [string]$WebAppUrl = ''
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$RepoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$DbName = 'sangam'
$DbUser = 'sangam'
$DbSecret = 'sangam-database-url'
$DbPasswordSecret = 'sangam-cloudsql-password'
$JwtSecret = 'sangam-jwt-secret'
$TickSecret = 'sangam-campaign-tick-secret'
$SchedulerJob = 'sangam-campaign-tick'
$Staging = $Stage -eq 'staging'
# Staging gets its own service, database, user and secrets. Production names stay
# exactly as they were, so nothing already deployed changes.
function StageName([string]$Name) { if ($Staging) { $Name -replace '^sangam-', 'sangam-staging-' } else { $Name } }
if ($Staging) {
    if (-not $PSBoundParameters.ContainsKey('Service')) { $Service = 'sangam-backend-staging' }
    if (-not $PSBoundParameters.ContainsKey('RuntimeAccountName')) { $RuntimeAccountName = 'sangam-backend-staging-run' }
    $DbName = 'sangam_staging'
    $DbUser = 'sangam_staging'
    $DbSecret = StageName $DbSecret
    $DbPasswordSecret = StageName $DbPasswordSecret
    $JwtSecret = StageName $JwtSecret
    $TickSecret = StageName $TickSecret
    $MinInstances = 0
    $MaxInstances = 1
}
$Connection = "${ProjectId}:${Region}:${SqlInstance}"
# Provider keys: env var name -> secret name. Without SARVAM_API_KEY the voice
# agents answer with canned fixture replies. SARVAM_SAMVAAD_API_KEY is the
# separate Voice Agents key (Settings -> API Key in the Samvaad dashboard); the
# two are not interchangeable. Without it /voice-agents returns fixtures.
$ProviderSecrets = [ordered]@{
    'SARVAM_API_KEY' = 'sangam-sarvam-api-key'
    'SARVAM_SAMVAAD_API_KEY' = 'sangam-sarvam-samvaad-api-key'
}
# Every other backend key comes from the launch manifest (deploy/launch/launch.json),
# the one list of credentials. kind=provider is asked for; kind=generate is random.
$GeneratedSecrets = [ordered]@{}
$RequiredProviders = @()
$manifest = $null
$ManifestPath = Join-Path $RepoRoot 'deploy/launch/launch.json'
if (Test-Path -LiteralPath $ManifestPath) {
    $manifest = Get-Content -Raw -LiteralPath $ManifestPath | ConvertFrom-Json
    foreach ($entry in $manifest.secrets) {
        if ('backend' -notin @($entry.services)) { continue }
        $required = $false
        if ($entry.PSObject.Properties['required']) { $required = [bool]$entry.required.$Stage }
        if ($entry.kind -eq 'provider') {
            $ProviderSecrets[$entry.env] = $entry.name
            if ($required) { $RequiredProviders += $entry.env }
        } elseif ($entry.kind -eq 'generate') {
            $GeneratedSecrets[$entry.env] = $entry.name
        }
    }
}
if ($Staging) {
    foreach ($key in @($ProviderSecrets.Keys)) { $ProviderSecrets[$key] = StageName $ProviderSecrets[$key] }
    foreach ($key in @($GeneratedSecrets.Keys)) { $GeneratedSecrets[$key] = StageName $GeneratedSecrets[$key] }
}
$ApiServices = 'run.googleapis.com', 'cloudbuild.googleapis.com', 'artifactregistry.googleapis.com',
    'secretmanager.googleapis.com', 'sqladmin.googleapis.com', 'cloudscheduler.googleapis.com'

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

function Get-SecretValue([string]$Name) {
    $value = gcloud secrets versions access latest --secret $Name --project $ProjectId 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    return ($value -join "`n")
}

# URL-safe (A-Z a-z 0-9 - _), so it needs no escaping inside a connection string.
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
            # Keep secret payloads in India too.
            gcloud secrets create $Name --replication-policy=user-managed --locations=$Region --data-file=$file --project $ProjectId *> $null
        }
        if ($LASTEXITCODE -ne 0) { throw "Could not store secret $Name." }
    } finally {
        [IO.File]::WriteAllBytes($file, (New-Object byte[] 256))
        Remove-Item -LiteralPath $dir -Recurse -Force
    }
}

Step 'Checking tools and billing'
foreach ($tool in 'gcloud', 'gh') {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool is not on PATH." }
}
if (-not $DryRun) {
    $billing = gcloud billing projects describe $ProjectId --format='value(billingEnabled)' 2>$null
    if ($billing -ne 'True') {
        throw "Billing is not linked to $ProjectId. Link it at https://console.cloud.google.com/billing/linkedaccount?project=$ProjectId and run this again."
    }
}

Step 'Enabling Google Cloud APIs'
Invoke-Cloud "gcloud services enable $($ApiServices -join ' ')" {
    gcloud services enable @ApiServices --project $ProjectId
}

Step "Cloud SQL Postgres $SqlInstance in $Region"
$instanceExists = $false
if (-not $DryRun) {
    gcloud sql instances describe $SqlInstance --project $ProjectId *> $null
    $instanceExists = $LASTEXITCODE -eq 0
}
if ($instanceExists) {
    Write-Host "  $SqlInstance exists; keeping it as it is"
} elseif ($Staging -and -not $DryRun) {
    throw "Staging shares $SqlInstance with production. Deploy production once first."
} else {
    # Choices:
    #  --edition=enterprise   shared-core and custom tiers need it; Enterprise Plus starts much larger
    #  public IP, no authorized networks: only the Cloud SQL connector (Cloud Run,
    #     cloud-sql-proxy) can reach it, always over TLS with IAM-checked access
    #  --ssl-mode=ENCRYPTED_ONLY   refuses unencrypted direct connections
    #  daily backups at 02:30 IST, 7 days of point-in-time recovery
    #  --deletion-protection   a stray delete command cannot drop the database
    if ($HighAvailability -and $SqlTier -in 'db-f1-micro', 'db-g1-small') {
        throw "-HighAvailability needs a dedicated-core tier, for example -SqlTier db-custom-1-3840."
    }
    $availability = if ($HighAvailability) { 'regional' } else { 'zonal' }
    Invoke-Cloud "create $SqlInstance ($SqlTier, $availability, POSTGRES_17; takes 5 to 10 minutes)" {
        gcloud sql instances create $SqlInstance --project $ProjectId --region $Region `
            --database-version POSTGRES_17 --edition enterprise --tier $SqlTier `
            --availability-type $availability --storage-type SSD --storage-size 10 --storage-auto-increase `
            --backup-start-time 21:00 --enable-point-in-time-recovery --retained-transaction-log-days 7 `
            --ssl-mode ENCRYPTED_ONLY --deletion-protection `
            --database-flags "max_connections=$DbMaxConnections"
    }
}
$dbExists = $false
if (-not $DryRun -and $instanceExists) {
    $dbs = gcloud sql databases list --instance $SqlInstance --project $ProjectId --format='value(name)'
    $dbExists = @($dbs) -contains $DbName
}
if (-not $dbExists) {
    Invoke-Cloud "create database $DbName" {
        gcloud sql databases create $DbName --instance $SqlInstance --project $ProjectId *> $null
    }
}
# The user's password lives only in Secret Manager. Re-running keeps it.
$dbPassword = if ($DryRun) { $null } else { Get-SecretValue $DbPasswordSecret }
if (-not $dbPassword) {
    $dbPassword = New-RandomToken
    Invoke-Cloud "store $DbPasswordSecret (random, not shown)" { Set-SecretValue $DbPasswordSecret $dbPassword }
}
$userExists = $false
if (-not $DryRun) {
    $users = gcloud sql users list --instance $SqlInstance --project $ProjectId --format='value(name)'
    $userExists = @($users) -contains $DbUser
}
$passwordFile = $null
try {
    if (-not $DryRun) {
        # gcloud sql users accepts the password only as an argument, so it is read
        # from a temp file inside the call and never typed or echoed. (It is briefly
        # visible to other processes on this PC, like any command-line argument.)
        $passwordFile = Join-Path ([IO.Path]::GetTempPath()) ('sangam-' + [Guid]::NewGuid().ToString('N'))
        [IO.File]::WriteAllText($passwordFile, $dbPassword, [Text.UTF8Encoding]::new($false))
    }
    if ($userExists) {
        Invoke-Cloud "set the password of database user $DbUser (from Secret Manager)" {
            gcloud sql users set-password $DbUser --instance $SqlInstance --project $ProjectId `
                --password (Get-Content -Raw -LiteralPath $passwordFile) *> $null
        }
    } else {
        Invoke-Cloud "create database user $DbUser" {
            gcloud sql users create $DbUser --instance $SqlInstance --project $ProjectId `
                --password (Get-Content -Raw -LiteralPath $passwordFile) *> $null
        }
    }
} finally {
    if ($passwordFile -and (Test-Path -LiteralPath $passwordFile)) {
        [IO.File]::WriteAllBytes($passwordFile, (New-Object byte[] 128))
        Remove-Item -LiteralPath $passwordFile -Force
    }
}
# asyncpg reaches Cloud SQL over the Unix socket Cloud Run mounts at /cloudsql/<connection>.
$cloudSqlUrl = "postgresql+asyncpg://${DbUser}:${dbPassword}@/${DbName}?host=/cloudsql/$Connection"
$dbPassword = $null

if ($ProvisionDatabaseOnly) {
    Write-Host "`nCloud SQL is ready: $Connection" -ForegroundColor Green
    Write-Host 'Next: pwsh -File .\deploy\cloudrun\migrate-neon-to-cloudsql.ps1, then run this script again without -ProvisionDatabaseOnly.'
    return
}

Step 'Pointing DATABASE_URL at Cloud SQL'
if ($DryRun) {
    Write-Host "  ${DbSecret}: would switch to Cloud SQL ($Connection)"
} else {
    $current = Get-SecretValue $DbSecret
    if ($current -and $current -like "*host=/cloudsql/$Connection*") {
        if ($current -ne $cloudSqlUrl) { Set-SecretValue $DbSecret $cloudSqlUrl }
        Write-Host "  $DbSecret already points at Cloud SQL"
    } else {
        if ($current -and $NonInteractive -and -not $FreshDatabase) {
            throw "$DbSecret points at another database. Run deploy.ps1 by hand once to switch it."
        }
        if ($current -and -not $FreshDatabase) {
            Write-Host '  DATABASE_URL still points at another database (Neon).' -ForegroundColor Yellow
            Write-Host '  Copy the data first: pwsh -File .\deploy\cloudrun\migrate-neon-to-cloudsql.ps1'
            $answer = Read-Host '  Has the migration script finished successfully? (y/N)'
            if ($answer -notmatch '^[yY]') { throw 'Stopped before switching databases. Nothing was deployed.' }
        }
        Set-SecretValue $DbSecret $cloudSqlUrl
        Write-Host "  $DbSecret now points at Cloud SQL ($Connection)"
    }
}
$cloudSqlUrl = $null

Step 'Storing app secrets in Secret Manager'
if (-not (Test-Secret $JwtSecret)) {
    Invoke-Cloud "create $JwtSecret (random, not shown)" { Set-SecretValue $JwtSecret (New-RandomToken) }
}
if (-not (Test-Secret $TickSecret)) {
    Invoke-Cloud "create $TickSecret (random, not shown)" { Set-SecretValue $TickSecret (New-RandomToken) }
}
$generatedRefs = @()
foreach ($envName in $GeneratedSecrets.Keys) {
    $secretName = $GeneratedSecrets[$envName]
    if (-not (Test-Secret $secretName)) {
        Invoke-Cloud "create $secretName (random, not shown)" { Set-SecretValue $secretName (New-RandomToken) }
    }
    $generatedRefs += $envName
}

Step 'Storing provider keys (Sarvam, Composio and the rest in deploy/launch/launch.json)'
$providerRefs = @()
foreach ($envName in $ProviderSecrets.Keys) {
    $secretName = $ProviderSecrets[$envName]
    if ($DryRun) { Write-Host "  ${secretName}: would prompt for $envName if missing"; continue }
    if (-not (Test-Secret $secretName)) {
        $value = if ($NonInteractive -or $Staging -or [Console]::IsInputRedirected) { '' } else { ConvertFrom-Secure (Read-Host -AsSecureString "Paste $envName (hidden, Enter to skip)") }
        if ($value.Trim()) {
            Set-SecretValue $secretName $value.Trim()
            Write-Host "  stored $secretName"
        }
        $value = $null
    }
    if (Test-Secret $secretName) { $providerRefs += $envName }
}
# The Play service account is a JSON file, stored by launch.ps1 -PlayServiceAccountFile.
if (-not $Staging -and -not $DryRun) {
    $playSecret = 'sangam-play-service-account'
    if (-not (Test-Secret $playSecret)) {
        throw "Missing $playSecret. Run deploy/launch/launch.ps1 -Keys -PlayServiceAccountFile <path to the JSON key>."
    }
    $ProviderSecrets['PLAY_SERVICE_ACCOUNT_JSON'] = $playSecret
    $providerRefs += 'PLAY_SERVICE_ACCOUNT_JSON'
}
$missingProviders = @($ProviderSecrets.Keys | Where-Object { $_ -notin $providerRefs })
$missingRequired = @($RequiredProviders | Where-Object { $_ -in $missingProviders })
if ($missingRequired -and -not $DryRun) {
    throw "Missing required keys for ${Stage}: $($missingRequired -join ', '). Run deploy/launch/launch.ps1 -Keys to add them."
}

Step 'Creating the runtime identity and granting access'
# The service runs as its own account that can read only these secrets and
# connect to Cloud SQL. The default compute account is used for the build only.
$runtimeEmail = "$RuntimeAccountName@$ProjectId.iam.gserviceaccount.com"
$runtimeAccount = "serviceAccount:$runtimeEmail"
$accountExists = $false
if (-not $DryRun) {
    gcloud iam service-accounts describe $runtimeEmail --project $ProjectId *> $null
    $accountExists = $LASTEXITCODE -eq 0
}
if (-not $accountExists) {
    Invoke-Cloud "create service account $runtimeEmail" {
        gcloud iam service-accounts create $RuntimeAccountName --display-name 'Sangam backend runtime' --project $ProjectId *> $null
    }
    if (-not $DryRun) { Start-Sleep -Seconds 15 }  # let IAM see the new account before binding it
}
foreach ($name in @($DbSecret, $JwtSecret, $TickSecret) + @($providerRefs | ForEach-Object { $ProviderSecrets[$_] }) + @($generatedRefs | ForEach-Object { $GeneratedSecrets[$_] })) {
    Invoke-Cloud "secretAccessor on $name" {
        gcloud secrets add-iam-policy-binding $name --member $runtimeAccount --role roles/secretmanager.secretAccessor --project $ProjectId *> $null
    }
}
Invoke-Cloud 'roles/cloudsql.client for the runtime account' {
    gcloud projects add-iam-policy-binding $ProjectId --member $runtimeAccount --role roles/cloudsql.client --condition=None *> $null
}
$projectNumber = if ($DryRun) { '<PROJECT_NUMBER>' } else { gcloud projects describe $ProjectId --format='value(projectNumber)' }
$buildAccount = "serviceAccount:$projectNumber-compute@developer.gserviceaccount.com"
Invoke-Cloud 'roles/run.builder for the build account (needed to build from source)' {
    gcloud projects add-iam-policy-binding $ProjectId --member $buildAccount --role roles/run.builder --condition=None *> $null
}

Step "Building and deploying $Service to $Region (takes a few minutes)"
# Choices:
#  FIREBASE_REQUIRE_VERIFIED_EMAIL=true   email accounts verify the address first (the app sends the link)
#  FORWARDED_ALLOW_IPS=*   Cloud Run's proxy addresses are not fixed, so uvicorn trusts them for logging
#  CLIENT_IP_FORWARDED_HOP=1   rate limits use the address Cloud Run appended (rightmost
#                              X-Forwarded-For entry), not one the client can forge
#  staging: USE_FIXTURES=true so Sarvam and Voice Agents answer with canned replies and cost nothing
$envVars = "ENVIRONMENT=$Stage,FIREBASE_PROJECT_ID=sangamitra-ai,FIREBASE_REQUIRE_VERIFIED_EMAIL=true,FORWARDED_ALLOW_IPS=*,CLIENT_IP_FORWARDED_HOP=1"
if ($Staging) { $envVars += ',USE_FIXTURES=true' }
$secretRefs = "DATABASE_URL=${DbSecret}:latest,JWT_SECRET=${JwtSecret}:latest,CAMPAIGN_TICK_SECRET=${TickSecret}:latest"
foreach ($envName in $providerRefs) { $secretRefs += ",$envName=$($ProviderSecrets[$envName]):latest" }
foreach ($envName in $generatedRefs) { $secretRefs += ",$envName=$($GeneratedSecrets[$envName]):latest" }
if ($Staging) { $envVars += ',BILLING_PROVIDER=test' }
$origins = @()
if ($WebAppUrl) {
    if ($WebAppUrl -notmatch '^https://[A-Za-z0-9.-]+/?$') { throw 'WebAppUrl must be an https origin, with no path.' }
    $webOrigin = $WebAppUrl.TrimEnd('/')
    $envVars += ",WEB_APP_URL=$webOrigin"
    $origins += $webOrigin
    if ($webOrigin -match '^https://([A-Za-z0-9-]+)\.web\.app$') { $origins += "https://$($Matches[1]).firebaseapp.com" }
}
# Consented voice samples (voice cloning) go to a private Cloud Storage bucket through its
# S3-compatible API, but only when the bucket exists (see deploy/launch/launch.json storage).
if ($manifest -and $manifest.PSObject.Properties['storage'] -and -not $DryRun) {
    $bucket = $manifest.storage.voiceSamples.$Stage
    gcloud storage buckets describe "gs://$bucket" --project $ProjectId *> $null
    if ($LASTEXITCODE -eq 0) {
        $envVars += ",S3_ENDPOINT_URL=https://storage.googleapis.com,S3_BUCKET=$bucket,S3_REGION=$Region"
        Write-Host "  voice samples: gs://$bucket"
    }
}
if ($CallEngineUrl) {
    if ($CallEngineUrl -notmatch '^https://[A-Za-z0-9.-]+(/[A-Za-z0-9._/-]*)?$') { throw 'CallEngineUrl must be an https address.' }
    $envVars += ",CALL_ENGINE_URL=$($CallEngineUrl.TrimEnd('/'))"
}
foreach ($pair in @(@('SAMVAAD_ORG_ID', $SamvaadOrgId), @('SAMVAAD_WORKSPACE_ID', $SamvaadWorkspaceId))) {
    $value = $pair[1].Trim()
    if ($value -and $value -notmatch '^[A-Za-z0-9._-]+$') { throw "$($pair[0]) has unexpected characters." }
    if ($value) { $envVars += ",$($pair[0])=$value" }
}
# Size each instance's DB pool so all instances together stay inside
# max_connections, keeping 10 back for the console and migrations. When the
# pool is full, a request waits DB_POOL_TIMEOUT_SECONDS and then fails, so the
# ceiling here is the real one.
# Production keeps StagingReserve connections back for the staging service, which
# gets exactly that many.
$budget = if ($Staging) { $StagingReserve + 10 } else { $DbMaxConnections - $StagingReserve }
$perInstance = [math]::Floor(($budget - 10) / $MaxInstances)
if ($perInstance -lt 6 -and -not $Staging) {
    throw "$MaxInstances instances x 6 connections do not fit in $DbMaxConnections connections. Lower -MaxInstances or raise -DbMaxConnections."
}
$poolSize = if ($Staging) { [math]::Max(1, $perInstance - 2) } else { [math]::Max(4, [math]::Floor($perInstance * 2 / 3)) }
$poolOverflow = $perInstance - $poolSize
$envVars += ",DB_POOL_SIZE=$poolSize,DB_MAX_OVERFLOW=$poolOverflow,DB_POOL_TIMEOUT_SECONDS=10"
Write-Host "  instances: $MinInstances to $MaxInstances; DB connections per instance: $perInstance of $DbMaxConnections"
# Billing was removed: drop the RevenueCat settings an earlier deploy left on the service.
$removeEnv = @()
$removeSecrets = @()
if (-not $DryRun) {
    $names = gcloud run services describe $Service --project $ProjectId --region $Region `
        --format='value(spec.template.spec.containers[0].env[].name)' 2>$null
    $present = @("$names" -split '[;,\s]+' | Where-Object { $_ })
    if ($present -contains 'REVENUECAT_ACCEPT_SANDBOX') { $removeEnv += 'REVENUECAT_ACCEPT_SANDBOX' }
    if ($present -contains 'REVENUECAT_WEBHOOK_AUTH') { $removeSecrets += 'REVENUECAT_WEBHOOK_AUTH' }
}
$extra = @()
# A new revision of an existing service can wait with no traffic under the tag
# `candidate` until launch.ps1 has tested it. (A brand-new service cannot.)
$serviceExists = $false
if (-not $DryRun) {
    gcloud run services describe $Service --project $ProjectId --region $Region *> $null
    $serviceExists = $LASTEXITCODE -eq 0
}
if ($NoTraffic -and ($serviceExists -or $DryRun)) { $extra += @('--no-traffic', '--tag', 'candidate') }
elseif ($NoTraffic) { Write-Warning "$Service does not exist yet, so it is deployed with traffic." }
if ($removeEnv) { $extra += @('--remove-env-vars', ($removeEnv -join ',')) }
if ($removeSecrets) { $extra += @('--remove-secrets', ($removeSecrets -join ',')) }
# --add-cloudsql-instances: mounts the Cloud SQL socket at /cloudsql/<connection>.
# --timeout 3600: live voice calls are WebSockets that last up to
#   SAMVAAD_MAX_SESSION_SECONDS (15 min). Cloud Run's default 300 s cut them at 5 min.
# --concurrency 80: requests plus open sockets per instance. Each live call and
#   each open app (realtime socket) takes one slot.
# --memory 1Gi: a live call buffers audio both ways; 512Mi left little room.
# --cpu-boost: faster cold starts.
# ALLOW_ORIGINS holds commas, so the env list switches gcloud's separator to '|'
# (the ^|^ prefix; see `gcloud topic escaping`). No value here contains '|'.
$envArg = $envVars
if ($origins) { $envArg = '^|^' + ($envVars -replace ',', '|') + '|ALLOW_ORIGINS=' + ($origins -join ',') }
Invoke-Cloud "gcloud run deploy $Service --source backend --add-cloudsql-instances $Connection --min-instances $MinInstances --max-instances $MaxInstances" {
    gcloud run deploy $Service --source (Join-Path $RepoRoot 'backend') --project $ProjectId --region $Region `
        --port 8000 --allow-unauthenticated --min-instances $MinInstances --max-instances $MaxInstances `
        --memory 1Gi --cpu 1 --concurrency 80 --timeout 3600 --cpu-boost `
        --service-account $runtimeEmail --add-cloudsql-instances $Connection `
        --update-env-vars $envArg --update-secrets $secretRefs @extra
}

Step 'Checking the service and scheduling campaign ticks'
if (-not $DryRun) {
    $url = gcloud run services describe $Service --project $ProjectId --region $Region --format='value(status.url)'
    # Webhook and connector callback URLs must name this service, not a Host header.
    if ($url -match '^https://') {
        Invoke-Cloud "gcloud run services update $Service --update-env-vars PUBLIC_BASE_URL=$url" {
            gcloud run services update $Service --project $ProjectId --region $Region --update-env-vars "PUBLIC_BASE_URL=$url"
        }
    }
    $testUrl = $url
    if ($NoTraffic -and $serviceExists) {
        $traffic = gcloud run services describe $Service --project $ProjectId --region $Region --format=json | ConvertFrom-Json
        $testUrl = @($traffic.status.traffic | Where-Object { $_.PSObject.Properties['tag'] -and $_.tag -eq 'candidate' }) | Select-Object -First 1.url
        if (-not $testUrl) { throw "No candidate URL found on $Service." }
    }
    $health = Invoke-WebRequest -Uri "$testUrl/health" -UseBasicParsing -TimeoutSec 60
    Write-Host "  $testUrl/health -> HTTP $($health.StatusCode)"
    $ready = Invoke-WebRequest -Uri "$testUrl/ready" -UseBasicParsing -TimeoutSec 60 -SkipHttpErrorCheck
    Write-Host "  $testUrl/ready -> HTTP $($ready.StatusCode) (503 means the database is not reachable; check the logs)"
}
if (-not $DryRun -and -not $Staging) {

    # Running campaigns advance once a minute even when nobody has the app open.
    # The header value is the shared secret; it is stored in the job config, which
    # only project owners and editors can read.
    $tick = Get-SecretValue $TickSecret
    try {
        gcloud scheduler jobs describe $SchedulerJob --location $Region --project $ProjectId *> $null
        $verb = if ($LASTEXITCODE -eq 0) { 'update' } else { 'create' }
        $headerArg = if ($verb -eq 'update') { '--update-headers' } else { '--headers' }
        gcloud scheduler jobs $verb http $SchedulerJob --location $Region --project $ProjectId `
            --schedule '* * * * *' --time-zone 'Asia/Kolkata' --uri "$url/campaigns/tick" --http-method POST `
            $headerArg "X-Scheduler-Secret=$tick" --attempt-deadline 60s *> $null
        if ($LASTEXITCODE -ne 0) { throw "Could not $verb the scheduler job $SchedulerJob." }
        Write-Host "  scheduler job ${SchedulerJob}: POST $url/campaigns/tick every minute"
    } finally {
        $tick = $null
    }

    Write-Host "  setting GitHub variable API_BASE_URL"
    gh variable set API_BASE_URL --body $url -R $Repo
    # The service URL never changes, so a failure here only matters on the first deploy.
    if ($LASTEXITCODE -ne 0) { Write-Warning "Could not set the GitHub variable API_BASE_URL. Set it to $url under Settings > Secrets and variables > Actions." }
    Write-Host "`nBackend URL: $url" -ForegroundColor Green
} elseif (-not $DryRun) {
    Write-Host "`nStaging backend URL: $url" -ForegroundColor Green
} elseif ($Staging) {
    Write-Host "  would check /health and /ready (staging: no scheduler job, no GitHub variable)"
} else {
    Write-Host "  would check /health and /ready, create scheduler job $SchedulerJob (every minute), set API_BASE_URL"
}
if ($Staging) { $missingProviders = @() }  # staging runs on fixtures
if ($missingProviders -contains 'SARVAM_API_KEY') {
    Write-Host "`nSARVAM_API_KEY is not set: voice agents answer with canned replies. Run this again and paste it." -ForegroundColor Yellow
}
if ($missingProviders -contains 'SARVAM_SAMVAAD_API_KEY') {
    Write-Host "`nSARVAM_SAMVAAD_API_KEY is not set: /voice-agents returns canned fixtures. Run this again and paste the Voice Agents key." -ForegroundColor Yellow
} elseif (-not $DryRun) {
    $current = gcloud run services describe $Service --project $ProjectId --region $Region --format='value(spec.template.spec.containers[0].env)'
    if ("$current" -notmatch 'SAMVAAD_WORKSPACE_ID') {
        Write-Host "`nSAMVAAD_ORG_ID / SAMVAAD_WORKSPACE_ID are not set: /voice-agents answers 503. Run again with -SamvaadOrgId and -SamvaadWorkspaceId." -ForegroundColor Yellow
    }
}
if (-not $DryRun) {
    # Read by launch.ps1: the URL to test (the candidate's own URL with -NoTraffic).
    Write-Output "SERVICE_URL=$testUrl"
}
