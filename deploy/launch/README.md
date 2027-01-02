# One-step production launch

`launch.ps1` takes Sangam from "keys in hand" to "live in production", testing at every step, with a way back. Run it yourself, in PowerShell 7, signed in with `gcloud auth login` (an owner of `vidyuthlabs-514315`) and `gh auth login`. Python 3 must be on PATH for the smoke test. The web app deploy (Firebase Hosting) also needs Node 20 and `gcloud auth application-default login` once.

```powershell
git pull
pwsh -File .\deploy\launch\launch.ps1 -Check        # which keys are set or missing; changes nothing
pwsh -File .\deploy\launch\launch.ps1 -Keys         # add the missing keys, deploy nothing
pwsh -File .\deploy\launch\launch.ps1 -StagingOnly  # keys + staging + test, production untouched
pwsh -File .\deploy\launch\launch.ps1               # the whole launch
pwsh -File .\deploy\launch\launch.ps1 -Rollback     # put the previous production revisions back
pwsh -File .\deploy\launch\launch.ps1 -DryRun       # print every step, create nothing
```

## Where the keys go

Keys are pasted into a hidden prompt in your own terminal. Each one is checked against its expected format and, where the provider offers a free read-only call (Plivo account, Composio auth configs), against the provider itself. Then it goes straight into Google Secret Manager, stored in Mumbai only. It is never shown, never saved in a file you keep, never put on a command line, and never sent to Claude, GitHub or a web page. The services read keys from Secret Manager at start-up through their own runtime accounts, which can read only their own secrets.

Why not a web page for typing keys: a page that can write production secrets is one more thing on the internet that can be attacked, and the backend would need permission to change its own secrets and start deploys. A hidden prompt on the owner's signed-in PC needs neither. To change one key by hand later, open it in the Secret Manager console and add a new version, then run `launch.ps1` again (or redeploy that part).

## What it does

1. **Keys.** Reads [launch.json](launch.json), the one list of every credential, and shows each as set or missing. Random secrets are generated. Provider keys are asked for.
2. **Staging.** Deploys every enabled part as its staging service: `sangam-backend-staging`, its own `sangam_staging` database on the same Cloud SQL instance, `sangam-staging-*` secrets, `USE_FIXTURES=true` (Sarvam and Voice Agents give canned replies, so nothing is paid), scale to zero, at most one instance, no scheduler job. Then it runs `e2e_smoke.py` against it. If that fails it stops, and production is untouched.
3. **Production candidate.** Deploys each part as a new revision with no traffic, tagged `candidate`, and runs the smoke test against the candidate addresses. If that fails it stops, and users stay on the old version.
4. **Launch.** You type `LAUNCH`. All traffic moves to the candidates, and the smoke test runs on the real addresses. If that fails, traffic moves back to the previous revisions by itself.
5. **After.** Sets `WEB_APP_URL` and `CALL_ENGINE_URL` for the apps (`API_BASE_URL` is set by `deploy.ps1`), starts the signed APK build (`android.yml`, artifact `sangamitra-release-apk`), and runs `monitoring.ps1`. That sets up uptime checks on each service's health path, an email alert when one fails for 5 minutes, and a monthly budget alert (`-MonthlyBudgetInr`, default Rs 3,000) that emails at 50, 90 and 100 percent.

The revisions that served before the launch are saved in `deploy/launch/.state/last-launch.json` (not in git, no secrets in it), so `-Rollback` works at any time later.

The database is not rolled back. Schema changes at start-up are additive (new tables and columns), so an older revision runs on the newer schema. A change that drops or renames a column needs its own plan before launch.

## The smoke test

`e2e_smoke.py` uses only the Python standard library.

- Health and readiness (`/health`, `/ready` with the database check).
- In production: `/docs`, `/openapi.json` and `/metrics` are closed.
- `X-Request-ID` is echoed, a CORS preflight from an unknown origin is refused, and an unsigned `/campaigns` returns 401.
- With `-E2EEmail`, the signed-in steps run. The test account is a normal verified email/password Firebase account with no admin role, and its password goes into the prompt once (secret `sangam-staging-e2e-password`). It signs in, reads the profile and business, creates a **simulation** campaign with three fake numbers, starts it, watches one simulated call settle, and cancels it. A simulation campaign never reaches Sarvam: `campaign_engine.advance()` returns before `_dial_live`, and the test refuses to start a campaign that is not in simulation mode. No `/ai/` route is called in production.
- The call engine's `/health` and the web app's `/` load, when those parts are enabled.

Unit tests: `python -m pytest deploy/launch/test_e2e_smoke.py -q`.

## Adding a part

Each part has an entry under `components` in `launch.json`, and is skipped while `"enabled": false`. Its deploy script must:

- take `-Stage staging|production`. Staging uses the service name in `launch.json` and the secret names with `sangam-` replaced by `sangam-staging-`.
- take `-NoTraffic`. On an existing service, deploy with `--no-traffic --tag candidate`.
- take `-NonInteractive`. Never prompt; stop with the name of any missing key.
- take `-DryRun`.
- print `SERVICE_URL=<url>` as its last line. With `-NoTraffic` that is the candidate's own URL.

Each new key goes under `secrets`, with `env`, `name`, `services`, `kind` (`provider` to ask for, `generate` for random, `managed` or `file` when the part's own script makes it), `required` per stage, `format`, `getIt` and, if there is one, a free read-only `check`. `deploy.ps1` picks up every `provider` and `generate` key whose `services` include `backend`, so a new backend key needs no change to the script.

Order: the backend first, then the call engine and the web app, both given `-BackendUrl`. The backend gets `CALL_ENGINE_URL` from the existing call engine service (Cloud Run addresses never change), so on the very first launch it has none until the next run. Only "call me" test calls need it.

## The web app

The web app is on Firebase Hosting (`sangamitra-ai`), not Cloud Run.

- Staging is the preview channel `staging`.
- The production candidate is the preview channel `candidate`.
- Moving traffic releases the candidate's version on the live channel, through the Hosting REST API. A rollback releases the version that was live before.
- The backend gets the web address as `WEB_APP_URL` and `ALLOW_ORIGINS`, plus the `firebaseapp.com` twin. The address is looked up from the channel, so on the very first launch it is set on the next run.
- Staging sets `BILLING_PROVIDER=test`. Production leaves it unset until a payment company is chosen, so checkout answers 503 and an admin switches plans on.
- Add the web host to Firebase Authentication > Settings > Authorized domains once.

## Cost of running it

Staging scales to zero and runs on fixtures, so it costs close to nothing between launches: a few rupees of build minutes per launch, and its database shares the production instance. Uptime checks are free. Each alert policy costs a few rupees a month.
