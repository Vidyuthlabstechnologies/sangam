<#
.SYNOPSIS
  Time the call engine's replies from Mumbai, where it runs, not from a test box abroad.

.DESCRIPTION
  RUN THIS YOURSELF, after agreeing to the spend: about Rs 2.5 of Sarvam usage
  per simulated call (3 by default) and a few rupees of Cloud Build and Cloud
  Run time. No phone call is made and no number is dialled.

  It builds the call engine image (backend/call_engine/Dockerfile) and runs
  call_engine/fast/latbench.py once as a Cloud Run job in asia-south1, with
  the Sarvam key from Secret Manager (sangam-sarvam-api-key, the one
  deploy-call-engine.ps1 uses). The benchmark plays a scripted Hindi caller
  into the engine's Plivo media socket and times each reply from the end of
  the caller's speech to the first audible sound, the way the public phone
  benchmark (openbenchmarks.com voice-agent-latency) does. It prints the
  summary line from the job's log.

  The job is left in place (it costs nothing while it is not running) so the
  next run only rebuilds and executes. Delete it with
  gcloud run jobs delete sangam-latbench --region asia-south1.

.EXAMPLE
  ./deploy/cloudrun/run-latbench.ps1 -DryRun
  ./deploy/cloudrun/run-latbench.ps1 -Calls 3
#>
#requires -Version 7
[CmdletBinding()]
param(
    [string]$ProjectId = 'vidyuthlabs-514315',
    [string]$Region = 'asia-south1',
    [ValidateRange(1, 10)][int]$Calls = 3,
    [string]$Job = 'sangam-latbench',
    [string]$RuntimeAccountName = 'sangam-call-engine-run',
    [string]$SarvamSecret = 'sangam-sarvam-api-key',
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$RepoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$BackendDir = Join-Path $RepoRoot 'backend'
$BuildConfig = Join-Path $BackendDir 'call_engine/cloudbuild.yaml'
$tag = Get-Date -Format 'yyyyMMdd-HHmmss'
$image = "$Region-docker.pkg.dev/$ProjectId/cloud-run-source-deploy/sangam-call-engine:latbench-$tag"
$runtimeEmail = "$RuntimeAccountName@$ProjectId.iam.gserviceaccount.com"

function Invoke-Cloud([string]$Label, [scriptblock]$Block) {
    Write-Host "==> $Label" -ForegroundColor Cyan
    if ($DryRun) { return }
    & $Block
    if ($LASTEXITCODE -ne 0) { throw "$Label failed (exit $LASTEXITCODE)." }
}

if (-not $DryRun) {
    gcloud secrets describe $SarvamSecret --project $ProjectId *> $null
    if ($LASTEXITCODE -ne 0) { throw "Secret $SarvamSecret not found. Run deploy-call-engine.ps1 first." }
    gcloud iam service-accounts describe $runtimeEmail --project $ProjectId *> $null
    if ($LASTEXITCODE -ne 0) { throw "Service account $runtimeEmail not found. Run deploy-call-engine.ps1 first." }
}

Invoke-Cloud "build $image" {
    gcloud builds submit $BackendDir --config $BuildConfig --substitutions "_IMAGE=$image" --project $ProjectId
}

$benchArgs = "-m,call_engine.fast.latbench,--calls,$Calls,--out,/tmp/latbench"
Invoke-Cloud "deploy job $Job in $Region" {
    gcloud run jobs deploy $Job --image $image --project $ProjectId --region $Region `
        --service-account $runtimeEmail --set-secrets "SARVAM_API_KEY=${SarvamSecret}:latest" `
        --command python --args $benchArgs --cpu 1 --memory 1Gi --task-timeout 1200 --max-retries 0
}

Invoke-Cloud "run $Job ($Calls simulated calls, about $([math]::Ceiling($Calls * 2.5)) rupees of Sarvam usage)" {
    gcloud run jobs execute $Job --project $ProjectId --region $Region --wait
}

if ($DryRun) { Write-Host 'DryRun: nothing was built or run.'; return }
Start-Sleep -Seconds 10
$filter = "resource.type=cloud_run_job AND resource.labels.job_name=$Job AND textPayload:LATBENCH_SUMMARY"
$line = gcloud logging read $filter --project $ProjectId --limit 1 --order desc --format 'value(textPayload)'
if (-not $line) { throw 'No LATBENCH_SUMMARY in the job log yet; look in Cloud Logging for the job.' }
$summary = ($line -replace '^.*?LATBENCH_SUMMARY ', '') | ConvertFrom-Json
$summary | ConvertTo-Json -Depth 6
Write-Host ''
Write-Host "Median wait: $($summary.ttfab_median_s) s, p95: $($summary.ttfab_p95_s) s, cut-offs: $($summary.cut_off_all)" -ForegroundColor Green
