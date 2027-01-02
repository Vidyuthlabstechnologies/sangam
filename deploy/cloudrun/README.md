# Backend on Cloud Run + Cloud SQL (Mumbai)

Runs the FastAPI backend in `backend/` on Google Cloud Run with a Cloud SQL Postgres 17, both in Mumbai (`asia-south1`), in project `vidyuthlabs-514315`. Application data, database backups and the secrets the script creates stay in India. Firebase Authentication (project `sangamitra-ai`) is a global Google service and stays as it is. Redis is not needed (limits on paid AI and calls are counted in Postgres; general flood limits stay in-process); Temporal, RabbitMQ, MinIO and Qdrant are not touched at startup.

There is no billing in the app any more (no Play Billing, RevenueCat or Razorpay). Calling is gated by agent bindings, which only an admin creates.

## Before you run it

- Run `gcloud auth list` and make sure the active account owns `vidyuthlabs-514315`. Billing is already linked.
- Install PowerShell 7 (`pwsh`) and the GitHub CLI (`gh`), signed in.
- Cost: about Rs 1,000 to 1,300 a month at pilot scale. The database is `db-f1-micro` (shared vCPU, 0.6 GB, 10 GB SSD, daily backups, 7 days of point-in-time recovery): about Rs 800 for the machine plus Rs 200 for storage and backups in Mumbai, at list price. Cloud Run runs with `-MinInstances 0` and is billed only while it serves a request, which at pilot traffic mostly stays inside Cloud Run's free monthly allowance. Cloud Scheduler's first 3 jobs are free. Shared-core machines have no Cloud SQL SLA; see Capacity for when to move up.

## Moving from Neon (Singapore) to Cloud SQL (Mumbai): once

From the repo root, in PowerShell 7:

```powershell
git pull
# 1. Create the Cloud SQL instance, database and user (5 to 10 minutes). Deploys nothing.
pwsh -File .\deploy\cloudrun\deploy.ps1 -ProvisionDatabaseOnly

# 2. Copy the data. Needs PostgreSQL 17 client tools and cloud-sql-proxy (see below).
pwsh -File .\deploy\cloudrun\migrate-neon-to-cloudsql.ps1

# 3. Straight after: switch the app to Cloud SQL and deploy.
pwsh -File .\deploy\cloudrun\deploy.ps1 -SamvaadOrgId <org> -SamvaadWorkspaceId <workspace>
```

Tools for step 2, once:

```powershell
winget install PostgreSQL.PostgreSQL.17     # then add C:\Program Files\PostgreSQL\17\bin to PATH
Invoke-WebRequest https://storage.googleapis.com/cloud-sql-connectors/cloud-sql-proxy/v2.14.1/cloud-sql-proxy.x64.exe -OutFile $env:USERPROFILE\cloud-sql-proxy.exe
# pass -ProxyPath $env:USERPROFILE\cloud-sql-proxy.exe if it is not on PATH
```

The migration script reads the direct Neon string from `.env.local` or a hidden prompt, starts `cloud-sql-proxy` with your gcloud sign-in, refuses to write into a non-empty database (pass `-Force` to redo it), copies with `pg_dump`/`pg_restore` in one transaction, compares every table's row count, and wipes the dump file. The app stays on Neon until step 3, so do step 3 right after step 2. Anything written to Neon in between is not copied.

Step 3 notices that `DATABASE_URL` still points at Neon and asks whether the migration finished before it switches. Keep the Neon project for a week as a fallback. To go back, store the old Neon URL in the `sangam-database-url` secret and redeploy.

If there is nothing in Neon worth keeping, skip step 2 and pass `-FreshDatabase` in step 3.

## Later deploys

```powershell
pwsh -File .\deploy\cloudrun\deploy.ps1 -DryRun   # lists every step, creates nothing
pwsh -File .\deploy\cloudrun\deploy.ps1
```

Each run is idempotent: the instance, database, user, secrets and scheduler job are created once and kept.

## Staging and candidates

`deploy/launch/launch.ps1` drives this script for a whole launch (see [deploy/launch/README.md](../launch/README.md)). The flags it uses work by hand too:

- `-Stage staging` deploys `sangam-backend-staging`, with its own `sangam_staging` database and user on the same instance, its own `sangam-staging-*` secrets, `USE_FIXTURES=true`, and at most one instance. There is no scheduler job and no GitHub variable. Production must exist first.
- `-NoTraffic` deploys a new production revision tagged `candidate` with no traffic. Move traffic with `gcloud run services update-traffic sangam-backend --to-revisions <revision>=100 --region asia-south1`.
- `-NonInteractive` never prompts.
- Production keeps `-StagingReserve` (4) database connections back for staging. With the defaults that gives 6 per instance instead of 7.
- Backend keys other than the database, JWT and tick secrets come from `deploy/launch/launch.json`.

## What the script sets up

- **Cloud SQL** `sangam-pg`: Postgres 17, Enterprise edition, zonal, 10 GB SSD that grows by itself, daily backups at 02:30 IST, 7 days of point-in-time recovery, deletion protection, TLS required, `max_connections=100`. It has a public IP with no authorized networks, so only the Cloud SQL connector (Cloud Run, `cloud-sql-proxy`) can reach it, after an IAM check.
- **Secrets** (Secret Manager, stored in `asia-south1`): `sangam-database-url`, `sangam-cloudsql-password`, `sangam-jwt-secret`, `sangam-campaign-tick-secret`, and the Sarvam keys `sangam-sarvam-api-key` and `sangam-sarvam-samvaad-api-key`, which it asks for while they are missing.
- **Runtime account** `sangam-backend-run`: reads those secrets and has `roles/cloudsql.client`, nothing else.
- **Cloud Run** `sangam-backend`, with the Cloud SQL socket mounted at `/cloudsql/vidyuthlabs-514315:asia-south1:sangam-pg`. `DATABASE_URL` is `postgresql+asyncpg://sangam:<password>@/sangam?host=/cloudsql/<connection>`.
- **Cloud Scheduler** job `sangam-campaign-tick`: `POST <backend>/campaigns/tick` every minute with the `X-Scheduler-Secret` header. Running calling campaigns keep dialling with the app closed, and pick up again when calling hours open at 09:00 IST.
- **Unused numbers**: once an hour the same tick gives back rented numbers whose plan ended, or whose account was deleted, at least 30 days ago (`NUMBER_RELEASE_AFTER_DAYS`; `0` keeps them all). A number is kept for its first six months, because Vobiz charges a fee for giving it up earlier. A release can be cancelled at Vobiz for 24 hours.
- **Renewals and refunds**: the same tick asks Google Play about subscriptions near their end date, and for refunded purchases once an hour. Changing `JWT_SECRET` makes stored purchase tokens unreadable; each owner then has to open the app once for renewals to be seen again. The Play service account needs the "View financial data" permission. For Apple, set the App Store Server Notifications URL (Version 2) in App Store Connect to `<backend>/billing/apple/notifications`.
- **GitHub variable** `API_BASE_URL`, used by the release APK build.
- Settings from the old RevenueCat setup (`REVENUECAT_WEBHOOK_AUTH`, `REVENUECAT_ACCEPT_SANDBOX`) are removed from the service. The old secret `sangam-revenuecat-webhook-auth` can be deleted in the console.

## Capacity

Measured with `backend/scripts/load_test.py` on one instance (1 vCPU, local Postgres, fixture AI replies), 2026-11-14:

- Signed-in API traffic: about 200 requests/s per instance before latency climbs.
- Live voice calls: 300 open calls on one instance. Each call takes one of the instance's 80 concurrency slots, so in practice an instance holds about 60 calls plus app traffic, and Cloud Run adds instances.
- The limit is database connections. Each instance opens up to `(DbMaxConnections - 10) / MaxInstances`; the defaults (40 and 4) give 7 per instance, enough for a pilot of a few businesses.
- Move up when calls queue or the database CPU stays high (Cloud SQL page in the console). The patch restarts the database for about a minute:

| Tier | Mumbai, about | Command |
|---|---|---|
| `db-f1-micro` (default) | Rs 1,000 | |
| `db-g1-small` (1.7 GB) | Rs 2,700 | `gcloud sql instances patch sangam-pg --tier db-g1-small --database-flags max_connections=100 --project vidyuthlabs-514315`, then deploy with `-DbMaxConnections 100 -MaxInstances 6` |
| `db-custom-1-3840` (dedicated vCPU, SLA) | Rs 5,000 | same, with `--tier db-custom-1-3840` |

`-DbMaxConnections` is applied only when the instance is created, so on an existing instance change the flag with the patch command first. `-MinInstances 1` keeps one instance always warm for about Rs 1,000 to 1,500 more.

## After the first deploy

- **Voice Agents (Samvaad):** pass `-SamvaadOrgId` and `-SamvaadWorkspaceId` once; they stay on the service. Give a business an agent with `PUT /voice-agents/bindings` as an admin. Outbound-call results come back to `<API_BASE_URL>/voice-agents/webhooks/outbound/<per-call secret>` automatically.
- **Logs:** `gcloud run services logs read sangam-backend --region asia-south1 --project vidyuthlabs-514315`.
- **Database console:** Cloud SQL Studio in the Cloud console, or `cloud-sql-proxy vidyuthlabs-514315:asia-south1:sangam-pg` and `psql "host=127.0.0.1 dbname=sangam user=sangam"` with the password from `gcloud secrets versions access latest --secret sangam-cloudsql-password`.

## Notes

- `--allow-unauthenticated` is intentional: the API verifies Firebase ID tokens itself, and webhooks check their own secrets.
- `backend/.dockerignore` and `backend/.gcloudignore` keep `.env`, local databases and keys out of the upload.
- Email accounts must verify their address (`FIREBASE_REQUIRE_VERIFIED_EMAIL=true`).
- `CLIENT_IP_FORWARDED_HOP=1` makes rate limits use the address Cloud Run appends to `X-Forwarded-For`, so a forged header cannot dodge them.
- A new secret version becomes `:latest` before the deploy finishes, so a failed deploy leaves the old revision reading the new value on its next cold start. Re-run the script after fixing the failure.
