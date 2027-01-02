<#
.SYNOPSIS
  Uptime checks, an email alert and a budget alert for Sangam's production services.

.DESCRIPTION
  Idempotent: re-running finds what exists by name and leaves it. launch.ps1 runs
  it after a launch; it can also be run alone.

    - One uptime check per Cloud Run service on its health path, every 5
      minutes, from Google's probes (free).
    - One email notification channel and one alert policy: it emails when any
      check fails from 2 or more probe regions for 5 minutes, and again when it
      recovers. Alert policies cost a few rupees a month.
    - Optional budget on the project's billing account: emails billing admins
      at 50, 90 and 100 percent of -MonthlyBudgetInr. It warns; it never stops
      services.

.EXAMPLE
  pwsh -File .\deploy\launch\monitoring.ps1 -Services sangam-backend -AlertEmail you@example.com
#>
#requires -Version 7
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Services,   # comma-separated Cloud Run service names
    [string]$AlertEmail = '',
    [ValidateRange(0, 10000000)][int]$MonthlyBudgetInr = 3000,
    [string]$HealthPath = '/health',
    [string]$ProjectId = 'vidyuthlabs-514315',
    [string]$Region = 'asia-south1',
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$Api = "https://monitoring.googleapis.com/v3/projects/$ProjectId"
$PolicyName = 'Sangam production down'

function Step([string]$Title) { Write-Host "==> $Title" -ForegroundColor Cyan }
function Note([string]$Text) { Write-Host "  $Text" }

function Invoke-Api([string]$Method, [string]$Url, $Body = $null) {
    $token = gcloud auth print-access-token 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $token) { throw 'gcloud auth print-access-token failed.' }
    $headers = @{ Authorization = "Bearer $token"; 'x-goog-user-project' = $ProjectId }
    $params = @{ Method = $Method; Uri = $Url; Headers = $headers; ContentType = 'application/json' }
    if ($null -ne $Body) { $params.Body = ($Body | ConvertTo-Json -Depth 20) }
    return Invoke-RestMethod @params
}

# Items of a list field in an API reply; an empty reply has no field at all.
function Get-List($Reply, [string]$Field) {
    if ($null -eq $Reply -or -not $Reply.PSObject.Properties[$Field]) { return @() }
    return @($Reply.$Field)
}

$names = @($Services -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ })

Step 'Enabling the Monitoring API'
if ($DryRun) { Note 'would enable monitoring.googleapis.com' }
else {
    gcloud services enable monitoring.googleapis.com billingbudgets.googleapis.com --project $ProjectId *> $null
    if ($LASTEXITCODE -ne 0) { throw 'Could not enable the Monitoring API.' }
}

Step 'Uptime checks'
$existing = if ($DryRun) { @() } else { Get-List (Invoke-Api GET "$Api/uptimeCheckConfigs") 'uptimeCheckConfigs' }
$checkIds = @()
foreach ($service in $names) {
    $display = "$service health"
    $found = @($existing | Where-Object { $_ -and $_.displayName -eq $display }) | Select-Object -First 1
    if ($found) { Note "$display exists"; $checkIds += ($found.name -split '/')[-1]; continue }
    if ($DryRun) { Note "would create $display (GET https://<$service>$HealthPath every 5 min)"; continue }
    $url = gcloud run services describe $service --project $ProjectId --region $Region --format='value(status.url)'
    if (-not $url) { Write-Warning "$service not found; no check made."; continue }
    $hostName = ([Uri]$url).Host
    $created = Invoke-Api POST "$Api/uptimeCheckConfigs" @{
        displayName       = $display
        monitoredResource = @{ type = 'uptime_url'; labels = @{ project_id = $ProjectId; host = $hostName } }
        httpCheck         = @{ path = $HealthPath; port = 443; useSsl = $true; validateSsl = $true; requestMethod = 'GET' }
        period            = '300s'
        timeout           = '10s'
    }
    $checkIds += ($created.name -split '/')[-1]
    Note "created $display"
}

Step 'Email alert'
if (-not $AlertEmail) { Write-Warning 'No -AlertEmail; skipping the alert.' }
elseif ($DryRun) { Note "would email $AlertEmail when a check fails for 5 minutes" }
else {
    $channels = Get-List (Invoke-Api GET "$Api/notificationChannels") 'notificationChannels'
    $channel = @($channels | Where-Object { $_ -and $_.type -eq 'email' -and $_.labels.email_address -eq $AlertEmail }) | Select-Object -First 1
    if (-not $channel) {
        $channel = Invoke-Api POST "$Api/notificationChannels" @{ type = 'email'; displayName = "Sangam alerts ($AlertEmail)"; labels = @{ email_address = $AlertEmail } }
        Note "created email channel for $AlertEmail"
    }
    $policies = Get-List (Invoke-Api GET "$Api/alertPolicies") 'alertPolicies'
    $policy = @($policies | Where-Object { $_ -and $_.displayName -eq $PolicyName }) | Select-Object -First 1
    $conditions = foreach ($id in $checkIds) {
        @{
            displayName        = "uptime check $id failing"
            conditionThreshold = @{
                filter         = "metric.type=`"monitoring.googleapis.com/uptime_check/check_passed`" AND metric.label.check_id=`"$id`" AND resource.type=`"uptime_url`""
                comparison     = 'COMPARISON_GT'
                thresholdValue = 1
                duration       = '300s'
                trigger        = @{ count = 1 }
                aggregations   = @(@{ alignmentPeriod = '1200s'; perSeriesAligner = 'ALIGN_NEXT_OLDER'; crossSeriesReducer = 'REDUCE_COUNT_FALSE'; groupByFields = @('resource.label.*') })
            }
        }
    }
    $body = @{
        displayName          = $PolicyName
        combiner             = 'OR'
        conditions           = @($conditions)
        notificationChannels = @($channel.name)
        alertStrategy        = @{ autoClose = '1800s' }
        documentation        = @{ mimeType = 'text/markdown'; content = 'A Sangam production service stopped answering its health check. Logs: gcloud run services logs read <service> --region asia-south1. Undo the last launch: pwsh -File .\deploy\launch\launch.ps1 -Rollback' }
    }
    if (-not $checkIds) { Write-Warning 'No uptime checks, so no alert policy.' }
    elseif ($policy) {
        Invoke-Api PATCH "https://monitoring.googleapis.com/v3/$($policy.name)?updateMask=conditions,notificationChannels,documentation" $body | Out-Null
        Note "updated alert '$PolicyName'"
    } else {
        Invoke-Api POST "$Api/alertPolicies" $body | Out-Null
        Note "created alert '$PolicyName' -> $AlertEmail"
    }
}

Step 'Budget alert'
if ($MonthlyBudgetInr -le 0) { Note 'skipped (-MonthlyBudgetInr 0)' }
elseif ($DryRun) { Note "would add a Rs $MonthlyBudgetInr monthly budget with emails at 50/90/100%" }
else {
    $billing = gcloud billing projects describe $ProjectId --format='value(billingAccountName)'
    $accountId = ($billing -split '/')[-1]
    if (-not $accountId) { Write-Warning 'No billing account linked; no budget made.' }
    else {
        $display = "Sangam $ProjectId monthly"
        $budgets = gcloud billing budgets list --billing-account $accountId --format='value(displayName)' 2>$null
        if (@($budgets) -contains $display) { Note "$display exists" }
        else {
            gcloud billing budgets create --billing-account $accountId --display-name $display `
                --budget-amount "${MonthlyBudgetInr}INR" --filter-projects "projects/$ProjectId" `
                --threshold-rule percent=0.5 --threshold-rule percent=0.9 --threshold-rule percent=1.0 *> $null
            if ($LASTEXITCODE -ne 0) { Write-Warning 'Could not create the budget (needs Billing Account Administrator, and the account currency must be INR).' }
            else { Note "created $display (Rs $MonthlyBudgetInr)" }
        }
    }
}
