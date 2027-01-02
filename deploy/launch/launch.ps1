<#
.SYNOPSIS
  One command from "keys in hand" to "Sangam live in production", with a test at
  every step and a way back.

.DESCRIPTION
  RUN THIS YOURSELF in your own terminal (PowerShell 7, signed in with
  `gcloud auth login` as an owner of the project, and `gh auth login`).
  Keys are typed into a hidden prompt here and go straight into Google Secret
  Manager in Mumbai. They are never shown, written to a file you keep, put on a
  command line, or sent anywhere else.

  In order:
    1. Keys: shows every credential in deploy/launch/launch.json as set or
       missing (never the value), asks for the missing ones, checks each against
       its format and, where the provider has a free read-only call, against the
       provider itself, and stores it. Random secrets are generated.
    2. Staging: deploys every enabled part as its staging service (fixture mode:
       no paid Sarvam or phone calls) and runs deploy/launch/e2e_smoke.py
       against it. A failure stops here; production is untouched.
    3. Production candidate: deploys every part as a new revision that gets no
       traffic, under the tag `candidate`, and runs the smoke test against those
       candidate addresses. A failure stops here; users still get the old version.
    4. Launch: asks you to type LAUNCH, moves all traffic to the candidates, and
       runs the smoke test again on the real addresses. If that fails, traffic
       goes back to the previous revisions by itself.
    5. After: sets the GitHub variables the apps need, starts the signed APK
       build, and sets up uptime checks, alerts and a budget alert
       (deploy/launch/monitoring.ps1).

  The previous revisions are saved in deploy/launch/.state/last-launch.json
  (no secrets in it), so `launch.ps1 -Rollback` puts them back at any time.

.PARAMETER Keys
  Only step 1: check and add keys, deploy nothing.

.PARAMETER Check
  Only print the key table. Changes nothing.

.PARAMETER StagingOnly
  Stop after step 2.

.PARAMETER Rollback
  Move production traffic back to the revisions recorded by the last launch.

.PARAMETER Yes
  Do not ask before moving production traffic (step 4). Use only when you
  watch the run.

.PARAMETER DryRun
  Print every step without creating, deploying or asking for anything.

.PARAMETER AlertEmail
  Where uptime alerts go. Defaults to the gcloud account.

.PARAMETER MonthlyBudgetInr
  Budget alert on the project's billing account (emails at 50, 90 and 100
  percent). 0 skips it. Default 3000.

.PARAMETER E2EEmail
  Email of the Firebase test account used by the signed-in smoke steps. Its
  password is kept in Secret Manager as sangam-staging-e2e-password.

.EXAMPLE
  pwsh -File .\deploy\launch\launch.ps1 -Check
  pwsh -File .\deploy\launch\launch.ps1 -Keys
  pwsh -File .\deploy\launch\launch.ps1
  pwsh -File .\deploy\launch\launch.ps1 -Rollback
#>
#requires -Version 7
[CmdletBinding()]
param(
    [switch]$Keys,
    [switch]$Check,
    [switch]$StagingOnly,
    [switch]$Rollback,
    [switch]$Yes,
    [switch]$DryRun,
    [string]$AlertEmail = '',
    [ValidateRange(0, 10000000)][int]$MonthlyBudgetInr = 3000,
    [string]$E2EEmail = '',
    [string]$SamvaadOrgId = '',
    [string]$SamvaadWorkspaceId = '',
    [string]$PlivoFromNumber = '',
    [string]$VobizFromNumber = '',
    # Path to the Google service account JSON that reads Play purchases. Stored once.
    [string]$PlayServiceAccountFile = ''
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$RepoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$Manifest = Get-Content -Raw -LiteralPath (Join-Path $PSScriptRoot 'launch.json') | ConvertFrom-Json
$ProjectId = $Manifest.project
$Region = $Manifest.region
$StateDir = Join-Path $PSScriptRoot '.state'
$StateFile = Join-Path $StateDir 'last-launch.json'
$E2EPasswordSecret = $Manifest.e2e.testPasswordSecret

function Step([string]$Title) { Write-Host "`n==> $Title" -ForegroundColor Cyan }
function Note([string]$Text) { Write-Host "  $Text" }
function Warn([string]$Text) { Write-Host "  $Text" -ForegroundColor Yellow }
function StageName([string]$Name, [string]$Stage) {
    if ($Stage -eq 'staging') { return $Name -replace '^sangam-', 'sangam-staging-' } else { return $Name }
}

# ---------- Secret Manager helpers (values never echoed) ----------

$script:ExistingSecrets = $null
function Get-ExistingSecrets {
    if ($DryRun) { return @() }
    if ($null -eq $script:ExistingSecrets) {
        $names = gcloud secrets list --project $ProjectId --format='value(name)' 2>$null
        if ($LASTEXITCODE -ne 0) { throw "Could not list secrets in $ProjectId. Is gcloud signed in as an owner?" }
        $script:ExistingSecrets = @($names | ForEach-Object { ($_ -split '/')[-1] })
    }
    return $script:ExistingSecrets
}
function Test-Secret([string]$Name) { return (Get-ExistingSecrets) -contains $Name }

function Get-SecretValue([string]$Name) {
    $value = gcloud secrets versions access latest --secret $Name --project $ProjectId 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    return ($value -join "`n")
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
    if ($DryRun) { Note "would store $Name"; return }
    $dir = Join-Path ([IO.Path]::GetTempPath()) ('sangam-' + [Guid]::NewGuid().ToString('N'))
    $file = Join-Path $dir 'value'
    New-Item -ItemType Directory -Path $dir | Out-Null
    try {
        [IO.File]::WriteAllText($file, $Value, [Text.UTF8Encoding]::new($false))
        if (Test-Secret $Name) {
            gcloud secrets versions add $Name --data-file=$file --project $ProjectId *> $null
        } else {
            # Payloads stay in India (user-managed replication, Mumbai only).
            gcloud secrets create $Name --replication-policy=user-managed --locations=$Region --data-file=$file --project $ProjectId *> $null
        }
        if ($LASTEXITCODE -ne 0) { throw "Could not store secret $Name." }
        $script:ExistingSecrets = @(Get-ExistingSecrets) + $Name
    } finally {
        [IO.File]::WriteAllBytes($file, (New-Object byte[] 512))
        Remove-Item -LiteralPath $dir -Recurse -Force
    }
}

# ---------- Free read-only provider checks ----------

# Returns $null when the key works, otherwise a short reason. Never includes the key.
function Test-ProviderKey($Entry, [string]$Value, [hashtable]$Entered) {
    if (-not $Entry.PSObject.Properties['check']) { return $null }
    $check = $Entry.check
    try {
        switch ($check.kind) {
            'http' {
                $headers = @{ $check.header = $Value }
                $r = Invoke-WebRequest -Uri $check.url -Method $check.method -Headers $headers -TimeoutSec 20 -SkipHttpErrorCheck -UseBasicParsing
                if ($r.StatusCode -ne [int]$check.expect) { return "the provider answered HTTP $($r.StatusCode)" }
            }
            'plivo-account' {
                $token = $Entered[$check.pairWith]
                if (-not $token) { return $null }  # checked when the token is entered
                $basic = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes("${Value}:$token"))
                $r = Invoke-WebRequest -Uri "https://api.plivo.com/v1/Account/$Value/" -Headers @{ Authorization = "Basic $basic" } -TimeoutSec 20 -SkipHttpErrorCheck -UseBasicParsing
                $basic = $null
                if ($r.StatusCode -ne 200) { return "Plivo answered HTTP $($r.StatusCode) (wrong Auth ID or token?)" }
            }
        }
    } catch {
        return "could not reach the provider ($($_.Exception.GetType().Name))"
    }
    return $null
}

function Read-Key($Entry, [string]$Stage, [bool]$Required) {
    $label = if ($Required) { 'required' } else { 'optional, Enter to skip' }
    if ($Entry.PSObject.Properties['getIt']) { Note "$($Entry.env): $($Entry.what)"; Note "  get it: $($Entry.getIt)" }
    for ($try = 1; $try -le 3; $try++) {
        $value = ConvertFrom-Secure (Read-Host -AsSecureString "  Paste $($Entry.env) for $Stage ($label, hidden)")
        $value = $value.Trim()
        if (-not $value) { return $null }
        if ($Entry.PSObject.Properties['format'] -and $value -notmatch $Entry.format) {
            Warn "That does not look like a $($Entry.env) (expected pattern $($Entry.format)). Try again."
            continue
        }
        return $value
    }
    Warn "Skipped $($Entry.env) after 3 tries."
    return $null
}

# ---------- Step 1: keys ----------

function Show-KeyTable {
    Step 'Keys (set or missing; values are never shown)'
    $rows = foreach ($entry in $Manifest.secrets) {
        $req = if ($entry.PSObject.Properties['required']) { $entry.required } else { $null }
        [pscustomobject]@{
            Key        = $entry.env
            For        = ($entry.services -join ', ')
            Production = if (Test-Secret $entry.name) { 'set' } elseif ($req -and $req.production) { 'MISSING' } else { '-' }
            Staging    = if (Test-Secret (StageName $entry.name 'staging')) { 'set' } elseif ($req -and $req.staging) { 'MISSING' } else { '-' }
            How        = $entry.kind
        }
    }
    # Plain lines rather than Format-Table, which prints nothing when output is redirected.
    Write-Host ('  {0,-24} {1,-20} {2,-11} {3,-9} {4}' -f 'Key', 'Used by', 'Production', 'Staging', 'How')
    foreach ($r in $rows) { Write-Host ('  {0,-24} {1,-20} {2,-11} {3,-9} {4}' -f $r.Key, $r.For, $r.Production, $r.Staging, $r.How) }
    foreach ($p in $Manifest.pending) { Warn "Not in the list yet: $p" }
}

function Add-Keys {
    Step 'Adding missing keys'
    $entered = @{}
    foreach ($stage in 'production', 'staging') {
        foreach ($entry in $Manifest.secrets) {
            $name = StageName $entry.name $stage
            if (Test-Secret $name) { continue }
            $required = $entry.PSObject.Properties['required'] -and [bool]$entry.required.$stage
            switch ($entry.kind) {
                'managed' { continue }   # the component's own deploy script makes it
                'file' { continue }      # given as a file to that script
                'generate' {
                    if ($stage -eq 'staging' -and -not $required) { continue }
                    Note "generating $name (random, not shown)"
                    Set-SecretValue $name (New-RandomToken)
                }
                'provider' {
                    # Staging runs on fixtures; only keys meant to have a test twin are asked for.
                    if ($stage -eq 'staging' -and -not ($required -or ($entry.PSObject.Properties['stagingKey'] -and $entry.stagingKey))) { continue }
                    if ($DryRun) { Note "would ask for $($entry.env) ($stage) and store it as $name"; continue }
                    $value = Read-Key $entry $stage $required
                    if (-not $value) {
                        if ($required) { Warn "$($entry.env) is still missing; production launch will stop until it is added." }
                        continue
                    }
                    $entered[$entry.env] = $value
                    $problem = Test-ProviderKey $entry $value $entered
                    # A pair (Plivo ID + token) is checked once both halves are in.
                    foreach ($other in $Manifest.secrets) {
                        if ($other.PSObject.Properties['check'] -and $other.check.PSObject.Properties['pairWith'] -and $other.check.pairWith -eq $entry.env -and $entered[$other.env]) {
                            $problem = Test-ProviderKey $other $entered[$other.env] $entered
                        }
                    }
                    if ($problem) {
                        Warn "$($entry.env) was not accepted: $problem. Not stored."
                        $entered.Remove($entry.env)
                        continue
                    }
                    Set-SecretValue $name $value
                    Note "stored $name"
                    $value = $null
                }
            }
        }
        if ($stage -eq 'staging') { $entered.Clear() }
    }
    if ($PlayServiceAccountFile -and -not $DryRun) {
        $json = Get-Content -Raw -LiteralPath $PlayServiceAccountFile
        $account = $json | ConvertFrom-Json
        if (-not ($account.PSObject.Properties['client_email'] -and $account.PSObject.Properties['private_key'])) {
            throw 'That file is not a Google service account key.'
        }
        Set-SecretValue 'sangam-play-service-account' $json
        Note 'stored sangam-play-service-account'
        $json = $null
        $account = $null
    }
    if ($E2EEmail -and -not (Test-Secret $E2EPasswordSecret) -and -not $DryRun) {
        $pw = ConvertFrom-Secure (Read-Host -AsSecureString "  Password of the test account $E2EEmail (hidden, Enter to skip)")
        if ($pw) { Set-SecretValue $E2EPasswordSecret $pw; Note "stored $E2EPasswordSecret" }
        $pw = $null
    }
}

# Required keys of the parts being launched that are not in Secret Manager yet.
function Get-MissingRequired([string]$Stage) {
    $enabled = @(Get-EnabledComponents | ForEach-Object { $_.name })
    $missing = @()
    foreach ($entry in $Manifest.secrets) {
        if ($entry.kind -notin 'provider', 'generate', 'file') { continue }
        if (-not ($entry.PSObject.Properties['required'] -and $entry.required.$Stage)) { continue }
        $used = @($entry.services | Where-Object { $enabled -contains $_ })
        if ($used.Count -eq 0) { continue }
        if (-not (Test-Secret (StageName $entry.name $Stage))) { $missing += $entry.env }
    }
    return $missing
}

# Backend first, then the call engine and web app, which are given its address. The backend
# gets the call engine's address from the existing service (Cloud Run URLs never change),
# so on the very first launch it has none until the next run; only "call me" needs it.
function Get-DeployOrder { Get-EnabledComponents | Sort-Object { @{ 'backend' = 0; 'call-engine' = 1; 'web' = 2 }[$_.name] } }

# ---------- Deploying ----------

function Get-EnabledComponents { @($Manifest.components | Where-Object { $_.enabled }) }

function Get-ServiceUrl([string]$Service) {
    gcloud run services describe $Service --project $ProjectId --region $Region --format='value(status.url)' 2>$null
}

# Runs one component's deploy script and returns the SERVICE_URL it prints last.
function Invoke-ComponentDeploy($Component, [string]$Stage, [bool]$Candidate, [hashtable]$Urls) {
    $script = Join-Path $RepoRoot $Component.script
    if (-not (Test-Path -LiteralPath $script)) { throw "$($Component.name): $($Component.script) not found." }
    $argsList = @('-NoProfile', '-File', $script, '-Stage', $Stage, '-NonInteractive')
    if ($Candidate) { $argsList += '-NoTraffic' }
    if ($DryRun) { $argsList += '-DryRun' }
    switch ($Component.name) {
        'backend' {
            if ($SamvaadOrgId) { $argsList += @('-SamvaadOrgId', $SamvaadOrgId) }
            if ($SamvaadWorkspaceId) { $argsList += @('-SamvaadWorkspaceId', $SamvaadWorkspaceId) }
            if (@($Manifest.components | Where-Object { $_.name -eq 'web' -and $_.enabled }).Count -gt 0) {
                $webUrl = Get-HostingUrl $Stage
                if ($webUrl) { $argsList += @('-WebAppUrl', $webUrl) }
            }
            $engine = @($Manifest.components | Where-Object { $_.name -eq 'call-engine' -and $_.enabled }) | Select-Object -First 1
            if ($engine -and -not $DryRun) {
                $engineUrl = Get-ServiceUrl $engine.services.$Stage
                if ($engineUrl) { $argsList += @('-CallEngineUrl', $engineUrl) }
            }
        }
        'call-engine' {
            if ($PlivoFromNumber) { $argsList += @('-PlivoFromNumber', $PlivoFromNumber) }
            if ($VobizFromNumber) { $argsList += @('-VobizFromNumber', $VobizFromNumber) }
            if ($Urls['backend']) { $argsList += @('-BackendUrl', $Urls['backend']) }
        }
        'web' {
            if ($Urls['backend']) { $argsList += @('-BackendUrl', $Urls['backend']) }
            Set-WebConfigEnv
        }
    }
    Note "pwsh $($Component.script) -Stage $Stage$(if ($Candidate) { ' -NoTraffic' })"
    $output = & pwsh @argsList 2>&1 | ForEach-Object { Write-Host "    $_"; "$_" }
    if ($LASTEXITCODE -ne 0) { throw "$($Component.name) $Stage deploy failed (exit $LASTEXITCODE). See the lines above." }
    if ($DryRun) { return "https://$($Component.services.$Stage)-dryrun.a.run.app" }
    $line = @($output | Where-Object { $_ -match '^SERVICE_URL=https://' }) | Select-Object -Last 1
    if (-not $line) { throw "$($Component.name) did not print SERVICE_URL=..." }
    return ($line -replace '^SERVICE_URL=', '').Trim()
}

function Invoke-Smoke([string]$Stage, [hashtable]$Urls) {
    $python = @('python', 'python3', 'py') | Where-Object { Get-Command $_ -ErrorAction SilentlyContinue } | Select-Object -First 1
    if (-not $python) { throw 'Python 3 is needed for the smoke test (python on PATH).' }
    $smokeArgs = @((Join-Path $PSScriptRoot 'e2e_smoke.py'), '--stage', $Stage)
    foreach ($c in Get-EnabledComponents) {
        if ($Urls[$c.name]) { $smokeArgs += @($c.smokeArg, $Urls[$c.name]) }
    }
    $reportDir = Join-Path $StateDir 'reports'
    New-Item -ItemType Directory -Force -Path $reportDir | Out-Null
    $smokeArgs += @('--json-out', (Join-Path $reportDir "$Stage-$(Get-Date -Format yyyyMMdd-HHmmss).json"))
    $envName = 'SANGAM_E2E_PASSWORD'
    try {
        if ($E2EEmail -and -not $DryRun -and (Test-Secret $E2EPasswordSecret)) {
            $gs = Get-Content -Raw -LiteralPath (Join-Path $RepoRoot $Manifest.e2e.firebaseApiKeyFrom) | ConvertFrom-Json
            $apiKey = $gs.client[0].api_key[0].current_key   # public web key, not a secret
            Set-Item "env:$envName" (Get-SecretValue $E2EPasswordSecret)
            $smokeArgs += @('--firebase-api-key', $apiKey, '--test-email', $E2EEmail, '--test-password-env', $envName)
        } else {
            Note 'no test account (-E2EEmail): signed-in steps are skipped'
        }
        Note "$python e2e_smoke.py --stage $Stage"
        if ($DryRun) { return $true }
        & $python @smokeArgs | ForEach-Object { Write-Host "    $_" }
        return ($LASTEXITCODE -eq 0)
    } finally {
        Remove-Item "env:$envName" -ErrorAction SilentlyContinue
    }
}

# ---------- Firebase Hosting (the web app) ----------
# The web app is not on Cloud Run. Its "candidate" is the preview channel `candidate`;
# moving traffic is a release of that channel's version on the live channel, and a
# rollback is a release of the version that was live before.
$HostingApi = "https://firebasehosting.googleapis.com/v1beta1/sites/$($Manifest.firebaseProject)/channels"
function Invoke-Hosting([string]$Method, [string]$Url) {
    $token = gcloud auth print-access-token 2>$null
    $headers = @{ Authorization = "Bearer $token"; 'x-goog-user-project' = $Manifest.firebaseProject }
    return Invoke-RestMethod -Method $Method -Uri $Url -Headers $headers -ContentType 'application/json'
}
function Get-HostingChannel([string]$Channel) {
    try { return Invoke-Hosting GET "$HostingApi/$Channel" } catch { return $null }
}
function Get-HostingVersion([string]$Channel) {
    $c = Get-HostingChannel $Channel
    if ($c -and $c.PSObject.Properties['release'] -and $c.release.PSObject.Properties['version']) { return $c.release.version.name }
    return $null
}
function Get-HostingUrl([string]$Stage) {
    if ($DryRun) { return $null }
    $c = Get-HostingChannel $(if ($Stage -eq 'staging') { 'staging' } else { 'live' })
    if ($c -and $c.PSObject.Properties['url'] -and ($Stage -eq 'staging' -or $c.PSObject.Properties['release'])) { return $c.url }
    return $null
}
# The web build reads its public Firebase config from env. Look it up once from the
# Firebase Management API unless it is already set. These are public values, not secrets.
function Set-WebConfigEnv {
    if ($DryRun -or ($env:SANGAM_FIREBASE_WEB_API_KEY -and $env:SANGAM_FIREBASE_WEB_APP_ID)) { return }
    $base = "https://firebase.googleapis.com/v1beta1/projects/$($Manifest.firebaseProject)/webApps"
    $apps = Invoke-Hosting GET $base
    $app = @(if ($apps -and $apps.PSObject.Properties['apps']) { $apps.apps } else { @() }) | Select-Object -First 1
    if (-not $app) { throw "No web app in Firebase project $($Manifest.firebaseProject). Add one under Project settings > Your apps > Web, then run again." }
    $config = Invoke-Hosting GET "$base/$($app.appId)/config"
    $env:SANGAM_FIREBASE_WEB_APP_ID = $app.appId
    $env:SANGAM_FIREBASE_WEB_API_KEY = $config.apiKey
    Note "web config: Firebase web app $($app.appId)"
}

function Test-IsHosting([string]$Service) {
    return @($Manifest.components | Where-Object { $_.services.production -eq $Service -and $_.PSObject.Properties['hosting'] }).Count -gt 0
}

# Revision currently holding 100% of a service's traffic, or $null.
function Get-ServingRevision([string]$Service) {
    if (Test-IsHosting $Service) { return Get-HostingVersion 'live' }
    $json = gcloud run services describe $Service --project $ProjectId --region $Region --format=json 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $json) { return $null }
    $svc = $json | ConvertFrom-Json
    $top = @($svc.status.traffic | Where-Object { $_.PSObject.Properties['percent'] -and $_.percent -eq 100 }) | Select-Object -First 1
    if (-not $top) { return $null }
    if ($top.PSObject.Properties['revisionName']) { return $top.revisionName }
    return $svc.status.latestReadyRevisionName
}

function Get-CandidateRevision([string]$Service) {
    if (Test-IsHosting $Service) { return Get-HostingVersion 'candidate' }
    $svc = gcloud run services describe $Service --project $ProjectId --region $Region --format=json | ConvertFrom-Json
    $c = @($svc.status.traffic | Where-Object { $_.PSObject.Properties['tag'] -and $_.tag -eq 'candidate' }) | Select-Object -First 1
    if ($c) { return $c.revisionName }
    return $svc.status.latestReadyRevisionName
}

function Set-Traffic([string]$Service, [string]$Revision) {
    Note "$Service -> $Revision (100%)"
    if ($DryRun) { return }
    if (Test-IsHosting $Service) {
        Invoke-Hosting POST "$HostingApi/live/releases?versionName=$([Uri]::EscapeDataString($Revision))" | Out-Null
        return
    }
    gcloud run services update-traffic $Service --project $ProjectId --region $Region --to-revisions "$Revision=100" *> $null
    if ($LASTEXITCODE -ne 0) { throw "Could not move traffic on $Service." }
    gcloud run services update-traffic $Service --project $ProjectId --region $Region --remove-tags candidate *> $null
}

function Restore-Previous([hashtable]$Previous) {
    Step 'Rolling back production traffic'
    foreach ($service in $Previous.Keys) {
        if ($Previous[$service]) { Set-Traffic $service $Previous[$service] }
        else { Warn "$service had no earlier revision (first launch); left as it is." }
    }
}

# ---------- Main ----------

Step 'Checking tools and sign-in'
foreach ($tool in 'gcloud', 'gh', 'pwsh') {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool is not on PATH." }
}
if (-not $DryRun) {
    $account = gcloud config get-value account 2>$null
    if (-not $account) { throw 'gcloud is not signed in. Run: gcloud auth login' }
    Note "gcloud account: $account, project $ProjectId, region $Region"
    if (-not $AlertEmail) { $AlertEmail = $account }
}
$components = Get-EnabledComponents
Note "parts to launch: $(($components | ForEach-Object { $_.name }) -join ', ')"
foreach ($skip in @($Manifest.components | Where-Object { -not $_.enabled })) { Warn "skipped until enabled: $($skip.name) ($($skip.enabledWhen))" }

if ($Rollback) {
    if (-not (Test-Path -LiteralPath $StateFile)) { throw "No ${StateFile}: nothing recorded to roll back to." }
    $saved = Get-Content -Raw -LiteralPath $StateFile | ConvertFrom-Json -AsHashtable
    Restore-Previous $saved.previous
    Write-Host "`nRolled back to the revisions recorded on $($saved.at)." -ForegroundColor Green
    return
}

Show-KeyTable
if ($Check) { return }
Add-Keys
if ($Keys) { Show-KeyTable; return }

Step 'Staging: deploy (fixture mode, nothing paid)'
$stagingUrls = @{}
foreach ($c in Get-DeployOrder) {
    $stagingUrls[$c.name] = Invoke-ComponentDeploy $c 'staging' $false $stagingUrls
}
Step 'Staging: end-to-end test'
if (-not (Invoke-Smoke 'staging' $stagingUrls)) { throw 'Staging test failed. Production was not touched.' }
Note 'staging passed'
if ($StagingOnly) { Write-Host "`nStaging is up and passed. Production untouched." -ForegroundColor Green; return }

$missing = if ($DryRun) { @() } else { Get-MissingRequired 'production' }
if ($missing) { throw "Production needs these keys first: $($missing -join ', '). Run: pwsh -File .\deploy\launch\launch.ps1 -Keys" }

Step 'Production: recording what serves now (for rollback)'
$previous = @{}
foreach ($c in $components) {
    $svc = $c.services.production
    $previous[$svc] = if ($DryRun) { "$svc-00001-old" } else { Get-ServingRevision $svc }
    Note "$svc now serves: $(if ($previous[$svc]) { $previous[$svc] } else { '(new service)' })"
}
if (-not $DryRun) {
    New-Item -ItemType Directory -Force -Path $StateDir | Out-Null
    @{ at = (Get-Date).ToString('o'); previous = $previous } | ConvertTo-Json | Set-Content -LiteralPath $StateFile
}

Step 'Production: deploy candidates with no traffic'
$candidateUrls = @{}
foreach ($c in Get-DeployOrder) {
    # Parts are told each other's real addresses, not the candidates', because traffic moves together.
    $real = @{}
    foreach ($k in $candidateUrls.Keys) { $real[$k] = if ($DryRun) { $candidateUrls[$k] } else { Get-ServiceUrl ($components | Where-Object name -eq $k).services.production } }
    # The web app needs the backend's real address before the backend exists here; it is stable.
    if ($c.name -eq 'web' -and -not $real['backend']) { $real['backend'] = Get-ServiceUrl ($components | Where-Object name -eq 'backend').services.production }
    $candidateUrls[$c.name] = Invoke-ComponentDeploy $c 'production' $true $real
}
Step 'Production: test the candidates'
if (-not (Invoke-Smoke 'production' $candidateUrls)) {
    throw 'The production candidates failed the test. Users still get the previous version; the candidates have no traffic.'
}

Step 'Launch'
if (-not $Yes -and -not $DryRun) {
    $answer = Read-Host '  Candidates passed. Type LAUNCH to move all production traffic to them'
    if ($answer -cne 'LAUNCH') { Write-Host 'Not launched. The candidates stay without traffic.'; return }
}
$liveUrls = @{}
try {
    foreach ($c in $components) {
        $svc = $c.services.production
        $rev = if ($DryRun) { "$svc-00002-new" } else { Get-CandidateRevision $svc }
        Set-Traffic $svc $rev
        $liveUrls[$c.name] = if ($DryRun -and $c.PSObject.Properties['hosting']) { "https://$($Manifest.firebaseProject).web.app" } elseif ($DryRun) { "https://$svc.a.run.app" } elseif ($c.PSObject.Properties['hosting']) { Get-HostingUrl 'production' } else { Get-ServiceUrl $svc }
    }
    Step 'Production: test the live addresses'
    if (-not (Invoke-Smoke 'production' $liveUrls)) { throw 'live smoke test failed' }
} catch {
    Warn "Launch problem: $($_.Exception.Message)"
    Restore-Previous $previous
    throw 'Launch rolled back. Users are on the previous version.'
}

Step 'Apps and monitoring'
if (-not $DryRun) {
    if ($liveUrls['call-engine']) {
        gh variable set CALL_ENGINE_URL --body $liveUrls['call-engine'] -R $Manifest.repo
        if ($LASTEXITCODE -ne 0) { Warn "Could not set CALL_ENGINE_URL; set it to $($liveUrls['call-engine']) in GitHub." }
    }
    if ($liveUrls['web']) {
        gh variable set WEB_APP_URL --body $liveUrls['web'] -R $Manifest.repo
        if ($LASTEXITCODE -ne 0) { Warn "Could not set WEB_APP_URL; set it to $($liveUrls['web']) in GitHub." }
    }
    gh workflow run android.yml --ref master -R $Manifest.repo
    if ($LASTEXITCODE -eq 0) { Note 'started the Android release build (artifact sangamitra-release-apk)' }
    else { Warn 'Could not start the Android workflow; run it from the Actions tab.' }
}
$monitoring = Join-Path $PSScriptRoot 'monitoring.ps1'
$monArgs = @('-NoProfile', '-File', $monitoring, '-AlertEmail', $AlertEmail, '-MonthlyBudgetInr', $MonthlyBudgetInr)
$monArgs += @('-Services', (($components | Where-Object { -not $_.PSObject.Properties['hosting'] } | ForEach-Object { $_.services.production }) -join ','))
if ($DryRun) { $monArgs += '-DryRun' }
& pwsh @monArgs
if ($LASTEXITCODE -ne 0) { Warn 'Monitoring setup had a problem (the launch itself is done). Re-run monitoring.ps1.' }

Write-Host "`nSangam is live." -ForegroundColor Green
foreach ($k in $liveUrls.Keys) { Write-Host "  $k : $($liveUrls[$k])" }
Write-Host '  Undo with: pwsh -File .\deploy\launch\launch.ps1 -Rollback'
