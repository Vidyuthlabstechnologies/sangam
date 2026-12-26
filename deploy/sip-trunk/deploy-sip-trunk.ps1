<#
.SYNOPSIS
  Put Sangam's own operator SIP trunk (Jio / Airtel / BSNL / Tata enterprise
  SIP) in front of the call engine: one small always-on VM in Mumbai.

.DESCRIPTION
  RUN THIS YOURSELF, after the operator has given you the parameter sheet and
  you have agreed to spend cloud credits on it. Nothing secret is echoed.

  Cloud Run only speaks HTTP/WebSocket, so SIP and RTP end on a GCE VM. It runs
  backend/call_engine/sip/gateway.py (a small SIP+RTP B2BUA, systemd unit
  sangam-sipgw). Each call is bridged to the engine's /sip/ws websocket; the
  conversation (Saaras -> LLM -> Bulbul) stays on Cloud Run, exactly as for Plivo.

  Steps:
    1. Enables Compute Engine and Secret Manager.
    2. Reserves a regional static IP (give it to the operator for whitelisting).
    3. Stores secrets in Secret Manager (India only): a generated
       SIP_GATEWAY_SECRET (shared with the engine) and, for a registering
       trunk, the trunk password if you type it.
    4. Creates a service account for the VM that can read only those secrets.
    5. Firewall: SIP (5060 udp+tcp) and RTP (10000-10200 udp) from the
       operator's SBC addresses only; the control port (8088 tcp) from the
       Cloud Run Direct VPC egress range only; SSH from IAP only.
    6. Creates the VM (e2-small, Ubuntu 24.04, 10 GB) with that IP and no
       other public port.
    7. Copies backend/call_engine/{__init__.py,sip/} and this folder to the VM
       and runs bootstrap.sh (venv, aiohttp, systemd unit), then checks /health.
    8. With -WireEngine: points the call engine at the gateway (Direct VPC
       egress, SIP_GATEWAY_URL on the VM's internal IP, SIP_GATEWAY_SECRET,
       SIP_CALLER_IDS, CALL_ENGINE_CARRIER).

  The last line printed is always SIPGW_PUBLIC_IP=<address> (empty with -DryRun).

.PARAMETER TrunkHost
  The operator SBC's signalling address, from the parameter sheet.

.PARAMETER SbcIps
  Every address the operator sends SIP or RTP from (signalling and media SBCs).
  Only these reach ports 5060 and 10000-10200. Defaults to TrunkHost.

.PARAMETER CallerIds
  Our trunk DIDs the engine may present as caller ID, in E.164 without '+',
  e.g. 918040000001. Stored as SIP_CALLER_IDS on the engine.

.PARAMETER AuthMode
  ip (the operator whitelists our static IP; the usual case) or register.

.PARAMETER EgressRange
  The CIDR of the subnet Cloud Run's Direct VPC egress uses (default: the
  region's 'default' subnet, 10.160.0.0/20 in asia-south1). Only it reaches
  the control port.

.PARAMETER WireEngine
  Also update the call engine service to use the gateway.

.PARAMETER DefaultCarrier
  With -WireEngine, CALL_ENGINE_CARRIER: plivo (default) keeps Plivo the
  default and SIP opt-in per call or per line; sip makes the trunk the default.

.PARAMETER DryRun
  Print every step without creating anything or asking for secrets.

.EXAMPLE
  ./deploy/sip-trunk/deploy-sip-trunk.ps1 -DryRun -TrunkHost 198.51.100.20
  ./deploy/sip-trunk/deploy-sip-trunk.ps1 -TrunkHost 198.51.100.20 -SbcIps 198.51.100.20,198.51.100.21 `
      -CallerIds 918040000001,918040000002 -WireEngine
#>
#requires -Version 7
[CmdletBinding()]
param(
    [string]$ProjectId = 'vidyuthlabs-514315',
    [string]$Region = 'asia-south1',
    [string]$Zone = 'asia-south1-a',
    [ValidateSet('staging', 'production')][string]$Stage = 'production',
    [string]$VmName = '',
    [string]$MachineType = 'e2-small',
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9.-]+$')][string]$TrunkHost,
    [ValidateRange(1, 65535)][int]$TrunkPort = 5060,
    [string]$TrunkDomain = '',
    [string[]]$SbcIps = @(),
    [ValidateSet('ip', 'register')][string]$AuthMode = 'ip',
    [string]$TrunkUsername = '',
    [ValidateSet('PCMA,PCMU', 'PCMU,PCMA', 'PCMA', 'PCMU')][string]$Codecs = 'PCMA,PCMU',
    [ValidateSet('e164', '91', 'national', '10')][string]$NumberStyle = 'e164',
    [ValidateSet('', 'e164', '91', 'national', '10')][string]$CallerIdStyle = '',
    [string[]]$CallerIds = @(),
    [ValidateRange(1, 100)][int]$MaxCalls = 20,
    [string]$Network = 'default',
    [string]$Subnet = 'default',
    [ValidatePattern('^\d{1,3}(\.\d{1,3}){3}/\d{1,2}$')][string]$EgressRange = '10.160.0.0/20',
    [string]$EngineService = '',
    [switch]$WireEngine,
    [ValidateSet('plivo', 'sip')][string]$DefaultCarrier = 'plivo',
    [switch]$NonInteractive,
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$RepoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$BackendDir = Join-Path $RepoRoot 'backend'
$GatewayPy = Join-Path $BackendDir 'call_engine/sip/gateway.py'

$IsStaging = $Stage -eq 'staging'
if (-not $VmName) { $VmName = if ($IsStaging) { 'sangam-sipgw-staging' } else { 'sangam-sipgw' } }
if (-not $EngineService) { $EngineService = if ($IsStaging) { 'sangam-call-engine-staging' } else { 'sangam-call-engine' } }
# pwsh -File passes '-SbcIps a,b' as one string; accept both forms.
$SbcIps = @($SbcIps | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() } | Where-Object { $_ })
$CallerIds = @($CallerIds | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim().TrimStart('+') } | Where-Object { $_ })
if (-not $SbcIps) { $SbcIps = @($TrunkHost) }
foreach ($did in $CallerIds) {
    if ($did -notmatch '^91\d{10}$') { throw "-CallerIds takes Indian DIDs in E.164 without '+', e.g. 918040000001; '$did' is not one." }
}
foreach ($ip in $SbcIps) {
    if ($ip -notmatch '^\d{1,3}(\.\d{1,3}){3}(/\d{1,2})?$') { throw "-SbcIps takes IPv4 addresses or CIDRs; '$ip' is not one." }
}
$SecretPrefix = if ($IsStaging) { 'sangam-staging-' } else { 'sangam-' }
$GatewaySecret = "${SecretPrefix}sip-gateway-secret"
$TrunkPasswordSecret = "${SecretPrefix}sip-trunk-password"
$AddressName = "$VmName-ip"
$AccountName = if ($IsStaging) { 'sangam-sipgw-stg' } else { 'sangam-sipgw' }
$NetTag = $VmName
$RtpPorts = '10000-10200'
$ControlPort = 8088
$ApiServices = 'compute.googleapis.com', 'secretmanager.googleapis.com', 'iap.googleapis.com'
$CanPrompt = -not $NonInteractive -and -not $DryRun -and -not [Console]::IsInputRedirected

function Step([string]$Title) { Write-Host "==> $Title" -ForegroundColor Cyan }

function Invoke-Cloud([string]$Label, [scriptblock]$Block) {
    Write-Host "  $Label"
    if ($DryRun) { return }
    & $Block
    if ($LASTEXITCODE -ne 0) { throw "$Label failed (exit $LASTEXITCODE)." }
}

function Test-Gcloud([string[]]$CommandArgs) {
    if ($DryRun) { return $false }
    & gcloud @CommandArgs --project $ProjectId *> $null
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
        if (Test-Gcloud @('secrets', 'describe', $Name)) {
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

function Set-FirewallRule([string]$Name, [string]$Allow, [string[]]$Sources, [string]$Description) {
    $ranges = $Sources -join ','
    if (Test-Gcloud @('compute', 'firewall-rules', 'describe', $Name)) {
        Invoke-Cloud "update firewall $Name ($Allow from $ranges)" {
            gcloud compute firewall-rules update $Name --allow $Allow --source-ranges $ranges --project $ProjectId *> $null
        }
    } else {
        Invoke-Cloud "create firewall $Name ($Allow from $ranges)" {
            gcloud compute firewall-rules create $Name --network $Network --direction INGRESS --action ALLOW `
                --rules $Allow --source-ranges $ranges --target-tags $NetTag --description $Description --project $ProjectId *> $null
        }
    }
}

Step "Stage $Stage, VM $VmName ($MachineType) in $Zone, project $ProjectId"
if (-not (Test-Path -LiteralPath $GatewayPy)) { throw 'backend/call_engine/sip/gateway.py is missing.' }
if ($AuthMode -eq 'register' -and -not $TrunkUsername) { throw '-AuthMode register needs -TrunkUsername.' }
Invoke-Cloud 'gcloud services enable compute, secretmanager, iap' { gcloud services enable @ApiServices --project $ProjectId }

Step 'Static IP (give this to the operator to whitelist)'
if (-not (Test-Gcloud @('compute', 'addresses', 'describe', $AddressName, '--region', $Region))) {
    Invoke-Cloud "reserve $AddressName in $Region" {
        gcloud compute addresses create $AddressName --region $Region --network-tier PREMIUM --project $ProjectId *> $null
    }
}
$publicIp = if ($DryRun) { '<STATIC_IP>' } else {
    "$(gcloud compute addresses describe $AddressName --region $Region --format='value(address)' --project $ProjectId)".Trim()
}
Write-Host "  $AddressName = $publicIp"

Step 'Storing secrets in Secret Manager'
if ($DryRun) {
    Write-Host "  ${GatewaySecret}: would generate if missing"
} elseif (-not (Test-Gcloud @('secrets', 'describe', $GatewaySecret))) {
    Set-SecretValue $GatewaySecret (New-RandomToken)
    Write-Host "  generated $GatewaySecret"
}
$readable = @($GatewaySecret)
if ($AuthMode -eq 'register') {
    if ($DryRun) {
        Write-Host "  ${TrunkPasswordSecret}: required for register mode; would prompt if missing"
    } elseif (-not (Test-Gcloud @('secrets', 'describe', $TrunkPasswordSecret))) {
        if (-not $CanPrompt) { throw "Required secret $TrunkPasswordSecret is missing (register mode)." }
        $typed = ConvertFrom-Secure (Read-Host '  SIP trunk password (from the operator; hidden)' -AsSecureString)
        if (-not $typed.Trim()) { throw 'No trunk password given.' }
        Set-SecretValue $TrunkPasswordSecret $typed.Trim()
        $typed = $null
        Write-Host "  stored $TrunkPasswordSecret"
    }
    $readable += $TrunkPasswordSecret
}

Step 'Service account for the VM that can read only these secrets'
$vmEmail = "$AccountName@$ProjectId.iam.gserviceaccount.com"
if (-not $DryRun -and -not (Test-Gcloud @('iam', 'service-accounts', 'describe', $vmEmail))) {
    Invoke-Cloud "create $vmEmail" {
        gcloud iam service-accounts create $AccountName --display-name "Sangam SIP gateway ($Stage)" --project $ProjectId
    }
    Start-Sleep -Seconds 15  # let IAM see the new account before binding it
}
foreach ($name in $readable) {
    Invoke-Cloud "secretAccessor on $name for $vmEmail" {
        gcloud secrets add-iam-policy-binding $name --member "serviceAccount:$vmEmail" `
            --role roles/secretmanager.secretAccessor --project $ProjectId *> $null
    }
}
Invoke-Cloud "roles/logging.logWriter for $vmEmail" {
    gcloud projects add-iam-policy-binding $ProjectId --member "serviceAccount:$vmEmail" `
        --role roles/logging.logWriter --condition=None *> $null
}

Step 'Firewall: SIP/RTP from the operator SBCs only, control from Cloud Run egress only'
Set-FirewallRule "$VmName-sip" 'udp:5060,tcp:5060' $SbcIps 'SIP signalling from the operator SBC'
Set-FirewallRule "$VmName-rtp" "udp:$RtpPorts" $SbcIps 'RTP media from the operator SBC'
Set-FirewallRule "$VmName-control" "tcp:$ControlPort" @($EgressRange) 'Call engine (Cloud Run Direct VPC egress) to the gateway control API'
Set-FirewallRule "$VmName-iap-ssh" 'tcp:22' @('35.235.240.0/20') 'SSH through IAP only'

Step "VM $VmName"
if (-not (Test-Gcloud @('compute', 'instances', 'describe', $VmName, '--zone', $Zone))) {
    Invoke-Cloud "create $VmName ($MachineType, ubuntu-2404-lts, 10 GB, address $AddressName)" {
        gcloud compute instances create $VmName --zone $Zone --machine-type $MachineType `
            --network-interface "network=$Network,subnet=$Subnet,address=$AddressName,network-tier=PREMIUM" `
            --image-family ubuntu-2404-lts-amd64 --image-project ubuntu-os-cloud `
            --boot-disk-size 10GB --boot-disk-type pd-balanced `
            --service-account $vmEmail --scopes cloud-platform `
            --tags $NetTag --shielded-secure-boot --shielded-vtpm --shielded-integrity-monitoring `
            --labels "app=sangam,role=sip-gateway,stage=$Stage" --project $ProjectId
    }
    if (-not $DryRun) { Start-Sleep -Seconds 30 }  # let sshd come up
}
$internalIp = if ($DryRun) { '<INTERNAL_IP>' } else {
    "$(gcloud compute instances describe $VmName --zone $Zone --format='value(networkInterfaces[0].networkIP)' --project $ProjectId)".Trim()
}
Write-Host "  internal IP $internalIp"

Step 'Gateway settings (no secrets)'
$engineUrl = ''
if (-not $DryRun) {
    $engineUrl = "$(gcloud run services describe $EngineService --region $Region --format='value(status.url)' --project $ProjectId 2>$null)".Trim()
    if (-not $engineUrl) { Write-Warning "$EngineService not found; SIPGW_ENGINE_URL is empty and incoming calls will be refused. Deploy the engine first." }
}
$envLines = [ordered]@{
    SIPGW_PUBLIC_IP = $publicIp
    SIPGW_BIND_IP = '0.0.0.0'
    SIPGW_SIP_PORT = '5060'
    SIPGW_RTP_PORTS = $RtpPorts
    SIPGW_TRUNK_HOST = $TrunkHost
    SIPGW_TRUNK_PORT = "$TrunkPort"
    SIPGW_TRUNK_DOMAIN = $TrunkDomain
    SIPGW_TRUNK_ALLOW_IPS = ($SbcIps -join ',')
    SIPGW_AUTH_MODE = $AuthMode
    SIPGW_USERNAME = $TrunkUsername
    SIPGW_CODECS = $Codecs
    SIPGW_NUMBER_STYLE = $NumberStyle
    SIPGW_CALLER_ID_STYLE = $CallerIdStyle
    SIPGW_SEND_PAI = 'true'
    SIPGW_ENGINE_URL = $engineUrl
    SIPGW_CONTROL_HOST = '0.0.0.0'
    SIPGW_CONTROL_PORT = "$ControlPort"
    SIPGW_MAX_CALLS = "$MaxCalls"
    SIPGW_LOG_LEVEL = 'INFO'
}
$envText = ($envLines.GetEnumerator() | ForEach-Object { "$($_.Key)=$($_.Value)" }) -join "`n"
foreach ($k in 'SIPGW_TRUNK_HOST', 'SIPGW_TRUNK_ALLOW_IPS', 'SIPGW_AUTH_MODE', 'SIPGW_CODECS', 'SIPGW_ENGINE_URL') {
    Write-Host "  $k=$($envLines[$k])"
}

Step 'Copying the gateway to the VM and starting it'
$bundleDir = Join-Path ([IO.Path]::GetTempPath()) ('sangam-sipgw-' + [Guid]::NewGuid().ToString('N'))
$bundle = "$bundleDir.tgz"
try {
    $sipDst = Join-Path $bundleDir 'backend/call_engine/sip'
    $trunkDst = Join-Path $bundleDir 'deploy/sip-trunk'
    New-Item -ItemType Directory -Force -Path $sipDst, $trunkDst | Out-Null
    Copy-Item (Join-Path $BackendDir 'call_engine/__init__.py') (Join-Path $bundleDir 'backend/call_engine/')
    Get-ChildItem (Join-Path $BackendDir 'call_engine/sip') -Filter '*.py' | Copy-Item -Destination $sipDst
    foreach ($f in 'requirements.txt', 'sangam-sipgw.service', 'bootstrap.sh') {
        Copy-Item (Join-Path $PSScriptRoot $f) $trunkDst
    }
    [IO.File]::WriteAllText((Join-Path $bundleDir 'gateway.env'), "$envText`n", [Text.UTF8Encoding]::new($false))
    Write-Host "  bundle: backend/call_engine/{__init__.py,sip/*.py}, deploy/sip-trunk/{requirements.txt,sangam-sipgw.service,bootstrap.sh}, gateway.env"
    Invoke-Cloud "tar $bundle" { tar -czf $bundle -C $bundleDir backend deploy gateway.env }
    Invoke-Cloud "gcloud compute scp (IAP) to ${VmName}:/tmp/" {
        gcloud compute scp $bundle (Join-Path $PSScriptRoot 'bootstrap.sh') "${VmName}:/tmp/" --zone $Zone --tunnel-through-iap --project $ProjectId
    }
    $remote = "sudo bash /tmp/bootstrap.sh /tmp/$(Split-Path $bundle -Leaf) $SecretPrefix"
    Invoke-Cloud "gcloud compute ssh (IAP): $remote" {
        gcloud compute ssh $VmName --zone $Zone --tunnel-through-iap --project $ProjectId --command $remote
    }
} finally {
    Remove-Item -Recurse -Force $bundleDir -ErrorAction SilentlyContinue
    Remove-Item -Force $bundle -ErrorAction SilentlyContinue
}

Step 'Call engine wiring'
$gatewayUrl = "http://${internalIp}:$ControlPort"
if ($WireEngine) {
    $engineEnv = "SIP_GATEWAY_URL=$gatewayUrl,CALL_ENGINE_CARRIER=$DefaultCarrier"
    if ($CallerIds) {
        # gcloud splits --update-env-vars on commas; ^@^ switches the delimiter.
        $engineEnv = "^@^SIP_GATEWAY_URL=$gatewayUrl@CALL_ENGINE_CARRIER=$DefaultCarrier@SIP_CALLER_IDS=$($CallerIds -join ',')"
    }
    $engineAccount = if ($DryRun) { '<ENGINE_SERVICE_ACCOUNT>' } else {
        "$(gcloud run services describe $EngineService --region $Region --format='value(spec.template.spec.serviceAccountName)' --project $ProjectId)".Trim()
    }
    Invoke-Cloud "secretAccessor on $GatewaySecret for $engineAccount" {
        gcloud secrets add-iam-policy-binding $GatewaySecret --member "serviceAccount:$engineAccount" `
            --role roles/secretmanager.secretAccessor --project $ProjectId *> $null
    }
    # Direct VPC egress, private ranges only: the engine reaches the VM's internal
    # IP, everything else (Sarvam, Plivo, the backend) still goes out directly.
    Invoke-Cloud "gcloud run services update $EngineService (Direct VPC egress on $Network/$Subnet, SIP env)" {
        gcloud run services update $EngineService --region $Region --project $ProjectId `
            --network $Network --subnet $Subnet --vpc-egress private-ranges-only `
            --update-env-vars $engineEnv --update-secrets "SIP_GATEWAY_SECRET=${GatewaySecret}:latest"
    }
    if (-not $DryRun -and $engineUrl) {
        $health = Invoke-RestMethod -Uri "$engineUrl/health" -TimeoutSec 90
        Write-Host "  $engineUrl/health sip=$($health.sip | ConvertTo-Json -Compress)"
    }
} else {
    Write-Host '  skipped (-WireEngine not given). To wire it later, run again with -WireEngine, or set on the engine:'
    Write-Host "    SIP_GATEWAY_URL=$gatewayUrl  SIP_GATEWAY_SECRET=<secret $GatewaySecret>  SIP_CALLER_IDS=<DIDs>"
    Write-Host "    and Direct VPC egress (--network $Network --subnet $Subnet --vpc-egress private-ranges-only)."
}

Write-Host ''
Write-Host 'Give the operator:' -ForegroundColor Yellow
Write-Host "  our signalling and media IP: $publicIp  (SIP UDP/TCP 5060, RTP UDP $RtpPorts)"
Write-Host "  codecs: $Codecs, ptime 20, DTMF RFC 4733 (telephone-event)"
Write-Host 'Done.' -ForegroundColor Green
Write-Output "SIPGW_PUBLIC_IP=$(if ($DryRun) { '' } else { $publicIp })"
