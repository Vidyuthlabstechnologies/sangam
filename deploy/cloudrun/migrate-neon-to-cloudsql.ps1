<#
.SYNOPSIS
  Copy the Sangam database from Neon (Singapore) to Cloud SQL (Mumbai), then check every table's row count.

.DESCRIPTION
  RUN THIS YOURSELF, after `deploy.ps1 -ProvisionDatabaseOnly` and before the
  next full `deploy.ps1`. The app keeps running on Neon while this copies, so
  run the deploy straight after it: anything written to Neon in between is not
  copied.

  Needs on your PC:
    * gcloud, signed in to the account that owns the project
    * PostgreSQL 17 client tools (pg_dump, pg_restore, psql):
        winget install PostgreSQL.PostgreSQL.17
      then add C:\Program Files\PostgreSQL\17\bin to PATH (or pass -PgBin).
    * cloud-sql-proxy v2:
        https://storage.googleapis.com/cloud-sql-connectors/cloud-sql-proxy/v2.14.1/cloud-sql-proxy.x64.exe
      saved as cloud-sql-proxy.exe somewhere on PATH (or pass -ProxyPath).

  What it does:
    1. Reads the DIRECT Neon connection string (from .env.local, or a hidden
       prompt) and the Cloud SQL password (from Secret Manager). Neither is
       printed or put on a command line; they go to the tools as PG* variables.
    2. Starts cloud-sql-proxy on 127.0.0.1:6543 with your gcloud sign-in.
    3. Refuses to write into a Cloud SQL database that already has tables,
       unless you pass -Force.
    4. pg_dump from Neon (custom format, no owners or grants), pg_restore into
       Cloud SQL.
    5. Compares the row count of every table on both sides and prints them.
    6. Overwrites and deletes the dump file (it holds personal data) and stops the proxy.

.EXAMPLE
  pwsh -File .\deploy\cloudrun\migrate-neon-to-cloudsql.ps1
#>
#requires -Version 7
[CmdletBinding()]
param(
    [string]$ProjectId = 'vidyuthlabs-514315',
    [string]$Region = 'asia-south1',
    [string]$SqlInstance = 'sangam-pg',
    [string]$PgBin = '',
    [string]$ProxyPath = 'cloud-sql-proxy',
    [int]$ProxyPort = 6543,
    # Overwrite into a Cloud SQL database that already has tables (drops and recreates them).
    [switch]$Force
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$RepoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$Connection = "${ProjectId}:${Region}:${SqlInstance}"
$DbName = 'sangam'
$DbUser = 'sangam'

function Step([string]$Title) { Write-Host "==> $Title" -ForegroundColor Cyan }

function Find-Tool([string]$Name) {
    if ($PgBin) {
        $candidate = Join-Path $PgBin "$Name$(if ($IsWindows) { '.exe' })"
        if (Test-Path -LiteralPath $candidate) { return $candidate }
    }
    $cmd = Get-Command $Name -ErrorAction SilentlyContinue
    if (-not $cmd) { throw "$Name is not on PATH. See the notes at the top of this script." }
    return $cmd.Source
}

function ConvertFrom-Secure([securestring]$Secure) {
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToGlobalAllocUnicode($Secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringUni($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeGlobalAllocUnicode($ptr) }
}

# Point libpq (pg_dump, psql) at one database through PG* variables, so no
# password is ever an argument.
function Use-Neon([string]$Raw) {
    $text = $Raw.Trim() -replace '^postgres(ql)?(\+asyncpg)?://', 'postgresql://'
    if ($text -notmatch '^postgresql://') { throw 'That is not a postgresql:// connection string.' }
    $uri = [Uri]$text
    if ($uri.Host -match '-pooler') { throw 'Use the DIRECT Neon connection string (host without "-pooler").' }
    $userInfo = $uri.UserInfo -split ':', 2
    $env:PGHOST = $uri.Host
    $env:PGPORT = if ($uri.Port -gt 0) { "$($uri.Port)" } else { '5432' }
    $env:PGUSER = [Uri]::UnescapeDataString($userInfo[0])
    $env:PGPASSWORD = if ($userInfo.Count -gt 1) { [Uri]::UnescapeDataString($userInfo[1]) } else { '' }
    $env:PGDATABASE = $uri.AbsolutePath.TrimStart('/')
    # Neon needs TLS. Honour an explicit sslmode in the string, else require it.
    $env:PGSSLMODE = if ($uri.Query -match '(?:^\?|&)sslmode=([a-z-]+)') { $Matches[1] } else { 'require' }
}

function Use-CloudSql([string]$Password) {
    $env:PGHOST = '127.0.0.1'
    $env:PGPORT = "$ProxyPort"
    $env:PGUSER = $DbUser
    $env:PGPASSWORD = $Password
    $env:PGDATABASE = $DbName
    # The proxy encrypts the hop to Cloud SQL; the local hop is loopback.
    $env:PGSSLMODE = 'disable'
}

function Clear-PgEnv {
    foreach ($name in 'PGHOST', 'PGPORT', 'PGUSER', 'PGPASSWORD', 'PGDATABASE', 'PGSSLMODE') {
        Remove-Item "Env:$name" -ErrorAction SilentlyContinue
    }
}

function Get-RowCounts([string]$Psql) {
    $tables = & $Psql -X -At -c "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
    if ($LASTEXITCODE -ne 0) { throw 'Could not list tables.' }
    $counts = [ordered]@{}
    foreach ($t in @($tables | Where-Object { $_ })) {
        $n = & $Psql -X -At -c "SELECT count(*) FROM public.""$t"""
        if ($LASTEXITCODE -ne 0) { throw "Could not count $t." }
        $counts[$t] = [long]$n
    }
    return $counts
}

Step 'Checking tools'
$pgDump = Find-Tool 'pg_dump'
$pgRestore = Find-Tool 'pg_restore'
$psql = Find-Tool 'psql'
$proxy = (Get-Command $ProxyPath -ErrorAction SilentlyContinue)?.Source
if (-not $proxy) { throw 'cloud-sql-proxy is not on PATH. See the notes at the top of this script.' }
# pg_dump refuses a server newer than itself with a clear message, so no version check here.
foreach ($tool in 'gcloud') {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool is not on PATH." }
}

Step 'Reading credentials'
$neon = $null
$envLocal = Join-Path $RepoRoot '.env.local'
if (Test-Path -LiteralPath $envLocal) {
    $line = Get-Content -LiteralPath $envLocal | Where-Object { $_ -match '^DATABASE_URL_UNPOOLED=' } | Select-Object -First 1
    if ($line -and (Read-Host 'Use the direct Neon URL from .env.local? (Y/n)') -notmatch '^[nN]') {
        $neon = ($line -replace '^DATABASE_URL_UNPOOLED=', '').Trim().Trim('"').Trim("'")
    }
}
if (-not $neon) {
    $neon = ConvertFrom-Secure (Read-Host -AsSecureString 'Paste the DIRECT Neon connection string (hidden)')
}
$cloudPassword = gcloud secrets versions access latest --secret sangam-cloudsql-password --project $ProjectId 2>$null
if ($LASTEXITCODE -ne 0 -or -not $cloudPassword) {
    throw 'No sangam-cloudsql-password in Secret Manager. Run deploy.ps1 -ProvisionDatabaseOnly first.'
}
$cloudPassword = ($cloudPassword -join '').Trim()

$work = Join-Path ([IO.Path]::GetTempPath()) ('sangam-migrate-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work | Out-Null
$dump = Join-Path $work 'neon.dump'
$proxyProc = $null
try {
    Step "Starting cloud-sql-proxy for $Connection on 127.0.0.1:$ProxyPort"
    $proxyLog = Join-Path $work 'proxy.log'
    $proxyProc = Start-Process -FilePath $proxy -PassThru -NoNewWindow `
        -ArgumentList @('--gcloud-auth', '--address', '127.0.0.1', '--port', "$ProxyPort", $Connection) `
        -RedirectStandardOutput $proxyLog -RedirectStandardError (Join-Path $work 'proxy.err')
    $deadline = (Get-Date).AddSeconds(30)
    $up = $false
    while ((Get-Date) -lt $deadline -and -not $up) {
        Start-Sleep -Milliseconds 500
        try {
            $client = [Net.Sockets.TcpClient]::new()
            $client.Connect('127.0.0.1', $ProxyPort)
            $up = $client.Connected
            $client.Dispose()
        } catch { }
    }
    if (-not $up) { throw "cloud-sql-proxy did not start. Its log: $proxyLog" }

    Step 'Checking the Cloud SQL database is empty'
    Use-CloudSql $cloudPassword
    $existing = & $psql -X -At -c "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"
    if ($LASTEXITCODE -ne 0) { throw 'Could not connect to Cloud SQL through the proxy.' }
    if ([int]$existing -gt 0 -and -not $Force) {
        throw "Cloud SQL already has $existing tables. Pass -Force to replace them with Neon's copy."
    }

    Step 'Dumping Neon (Singapore)'
    Use-Neon $neon
    & $pgDump --format=custom --no-owner --no-privileges --no-publications --no-subscriptions --file $dump
    if ($LASTEXITCODE -ne 0) { throw 'pg_dump failed.' }
    $neonCounts = Get-RowCounts $psql
    Write-Host "  $($neonCounts.Count) tables, $([math]::Round((Get-Item $dump).Length / 1MB, 1)) MB"

    Step 'Restoring into Cloud SQL (Mumbai)'
    Use-CloudSql $cloudPassword
    $restoreArgs = @('--no-owner', '--no-privileges', '--dbname', $DbName, '--exit-on-error', '--single-transaction')
    if ($Force) { $restoreArgs += @('--clean', '--if-exists') }
    & $pgRestore @restoreArgs $dump
    if ($LASTEXITCODE -ne 0) { throw 'pg_restore failed; nothing was committed (single transaction). Fix the error above and run again.' }

    Step 'Comparing row counts'
    $cloudCounts = Get-RowCounts $psql
    $bad = 0
    foreach ($t in $neonCounts.Keys) {
        $c = if ($cloudCounts.Contains($t)) { $cloudCounts[$t] } else { -1 }
        $mark = if ($c -eq $neonCounts[$t]) { 'ok' } else { $bad++; 'MISMATCH' }
        Write-Host ("  {0,-36} neon {1,8}  cloudsql {2,8}  {3}" -f $t, $neonCounts[$t], $c, $mark)
    }
    if ($bad) { throw "$bad table(s) differ. Do not switch yet; run again with -Force." }
    Write-Host "`nAll $($neonCounts.Count) tables match. Now run: pwsh -File .\deploy\cloudrun\deploy.ps1" -ForegroundColor Green
    Write-Host 'Keep the Neon project for a week as a fallback, then delete it.'
} finally {
    Clear-PgEnv
    $neon = $null
    $cloudPassword = $null
    if ($proxyProc -and -not $proxyProc.HasExited) { Stop-Process -Id $proxyProc.Id -Force }
    if (Test-Path -LiteralPath $dump) {
        $len = (Get-Item -LiteralPath $dump).Length
        [IO.File]::WriteAllBytes($dump, (New-Object byte[] ([math]::Min($len, 64MB))))
    }
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
