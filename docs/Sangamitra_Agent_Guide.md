# Sangamitra | Engineering and launch guide

**For the next AI agent and the engineer reviewing its work**
**Review date** 2 January 2027 · **Market** India · **Repository** [Vidyuthlabstechnologies/sangam](https://github.com/Vidyuthlabstechnologies/sangam)

**Current decision** Keep this in staging. Start with the [pilot queue](#4-work-queue-in-release-order). The immediate dependencies are authorized Vobiz routing, a working staging environment and a Mac to compile iOS. The [access checklist](#6-access-and-credentials-by-phase) identifies who needs each setting. The [test runbook](#7-verification-and-release-runbook) defines the evidence required for release.

## 1. Make the first call useful

A shop owner should be able to paste a public website, describe a business in everyday language, or combine both. The owner sees the exact words the receptionist can say, corrects anything uncertain, tries a question and can return later without starting over. Once the business and its number are eligible, it receives one dedicated line. A meaningful inbound conversation proves the route.

**What we can offer in a pilot** is an immediate setup preview with owner-approved answers and a path to verified phone activation. The founder’s target is a working line in two to three minutes for an already eligible customer. We have no production timing evidence yet. Measure first-time verification separately. Never advertise zero hallucinations, instant KYC, guaranteed uptime or live availability for every business.

**Start with this example**

> We are Lakeside Dental. We do check-ups and braces. Open Monday to Saturday, 10 am to 6 pm. Consultation fee is ₹500.

1. Extract the name, services, opening hours and consultation fee. Keep the source text visible. Ask the owner to correct or remove conflicting claims.
2. Try “What is your consultation fee?” The answer should be the approved ₹500. Try “Is a home visit also ₹500?” The receptionist should acknowledge the unknown and queue the question once. An owner answering “We don’t offer home visits” must change the next matching response.
3. Retry with a brokerage that offers site visits and has no listed prices. It must inherit no clinic answers. A hospital gets administrative answers only. Do not infer treatment, emergency capability or a doctor’s availability.
4. Verify the number in a staging environment with two separate tenants. Call both from an external phone. Record tenant, masked destination, answer, elapsed time and evidence ID. Keep documents, phone numbers, tokens and raw transcripts out of the report.

## 2. Where work stands

This handoff covers the changes on `codex/verified-receptionist`, stacked on [PR 33](https://github.com/Vidyuthlabstechnologies/sangam/pull/33) at `0bde5c6`. Check the live base and head before editing. Stacked branches can diverge. Code on a branch is no evidence that production runs it.

| Area | Implemented here | Remaining proof or work |
|---|---|---|
| Intake | Text, public webpage, saved profile, basic structured data and FAQ extraction. Removed sample supplier details from generic setup. Hospital preview keeps administrative answers and drops emergency, ICU, treatment and doctor-availability claims. | Real websites, dynamic pages, non-English descriptions, multiple branches, conflicting addresses, website ownership and review for high-risk claims. |
| Answers | The new receptionist matches approved topics and exact questions, reads the owner’s wording and queues unknowns. Conflicting alternatives are blocked. An owner answer now covers a later paraphrase of the same question, without applying a different fee. | Broader synonyms are still limited. Exact answers may be wrong if owners approve bad data. Speech recognition, translations and the separate generative agent flow still need evaluation. |
| Review | A versioned owner inbox supports preview and future calls. Stale edits are rejected. | Dismiss, edit and expire questions, merge paraphrases, review audit history, push notifications, caller privacy screening, moderation and escalation. |
| Phone | Vobiz hosted verification and assignment from configured inventory behind a flag. Existing Plivo forwarding remains separate. | Provider consent, live credentials, approved customer, approved plan, confirmed SIP delivery after assignment, external test calls, ongoing suspension and reconciliation. |
| Reliability | Late campaign results are tied to an attempt. Duplicate settlement, opt-out handling, draft publishing, claim checks, uploads and transfer labels have regression coverage. | Run these races on PostgreSQL with multiple workers, replay out-of-order provider events, reconcile against carrier invoices and monitor failures. |
| Android | Compose receptionist, authenticated API, owner review, test, inbox and hosted KYC. Build targets SDK 36. | Physical phone testing, production Firebase config, upload certificate, signed AAB, Play testing track, policy forms and review. |
| iOS | New SwiftUI client with registration, email verification, login, password reset, setup, trial, inbox, hosted verification, account deletion, app icon and XcodeGen project. | Xcode build and signing, TestFlight, device tests, VoiceOver, parity review, Apple metadata and review. There is no compiled iOS release in this handoff. |
| Money | Existing plan checks protect phone activation. An administrator can approve a pilot plan. | Automatic payment verification, entitlements, renewal, refunds, reconciliation, price disclosure, support and store-specific billing review. |
| Release | Device and service acceptance tests are specified below. | Neither store has been submitted from this change. The release owner handles the developer accounts. Confirm app records and assigned access before requesting new credentials. |

**Evidence from this checkout**

- Backend tests ran with temporary databases, fixture identities and mocked external services. **729 passed, 2 skipped.** The connector module is absent from this stack, and a separate Qdrant test is explicitly skipped. Type checking reported no issues in 135 files. Ruff’s blocking checks passed.
- The Lakeside Dental description extracted the name, check-ups and braces, Monday to Saturday hours and the ₹500 consultation fee. “What is your consultation fee?” returned ₹500. “Is a home visit also ₹500?” queued once. After the owner answered “We don’t offer home visits.”, both that question and “Do you offer home visits?” returned the approved wording. A brokerage preview inherited no clinic fee. A hospital preview kept hours and the consultation fee, dropped “Emergency and ICU”, and refused to approve those clinical claims.
- **48 of 48** authenticated preview → approval → first-answer cases succeeded, covering text and a fixture site for each of 24 catalog categories. One local run measured 67 ms median and 201 ms p95. Owner time, internet fetch, carrier, speech services and app UI were excluded. This tests the flow with simple service sentences. It does not prove domain expertise.
- **19 of 19** local SIP simulator checks passed with simulated operator and AI components. The approved-only turn processor and mocked Vobiz API flow are separate tests. No real Vobiz number, paid inference or public phone network was used for these results.
- Android debug APK built and the manifest confirmed API 36. The full JVM suite passed 92 tests on `8a2118f`. These include screenshot renders without visual assertions. Inspect the actual images after UI changes. The follow-up reduces the language chooser, localizes initial fields and replaces a missing screenshot fixture. This does not establish release signing or real-device performance.
- Swift files and project configuration passed parser checks only. Record the first successful Xcode build with the exact commit, SDK, dependency lock and device OS.

## 3. Find the right code before editing

| Surface | Start here |
|---|---|
| Owner API | `backend/app/api/receptionist.py`, `backend/app/models/receptionist.py`, `backend/app/core/owner_questions.py` |
| Public site and existing profile | `backend/app/core/onboarding_engine.py`, `backend/app/core/business_setup.py`, `backend/app/api/business_setup.py` |
| Answers, speech and tools | `backend/agent_brain/frontdesk.py`, `backend/agent_brain/guard.py`, `backend/app/core/agent_service.py`, `backend/call_engine/bot.py` and `runtime.py` |
| Mobile | `android/app/src/main/java/com/sangam/app/ui/screens/ReceptionistSetup.kt` and `OnboardingWizardScreen.kt`, corresponding `network` DTOs and `ApiService.kt`, `ios/Sources`, `ios/project.yml` |
| Numbers | `backend/app/core/vobiz.py`, `backend/app/api/lines.py`, `backend/app/api/agents.py`, `backend/call_engine/server.py` and `deploy/sip-trunk` |
| Existing full agent editor | `backend/app/api/agent_setup.py` and `backend/app/core/agent_versions.py`. This is a separate generative path. Retain the guarded receptionist’s explicit approval requirement. |
| Plans and operations | `backend/app/core/plan_access.py`, `backend/app/api/voice_agents.py`, `backend/app/core/campaign_engine.py`, `backend/app/core/account_deletion.py` and `backend/app/config.py` |
| Distribution | `android/build-play-bundle.sh`, `ios/check.sh`, `.github/workflows/android.yml`, `.github/workflows/launch-readiness.yml`, `docs/PLAY_CONSOLE.md`, `backend/app/core/legal_content.py` |

**Branch dependencies.** Review [open PRs](https://github.com/Vidyuthlabstechnologies/sangam/pulls) before cherry-picking. Inspect #21 → #31 → #32 → #33 and their actual ancestry. #31 covers call results and plan checks, #32 versions and spoken setup, #33 business details, documents and handover. Compare #22, #23, #28 and #30 against the integrated call engine, agent, voice and performance code. Inspect #24 for connectors, #25 for deployment, #26 for the rest of Android, and #27 for web billing. Keep #29’s hardware experiment separate. Reconcile duplicate routes, mobile contracts and database changes explicitly. Running CI against this feature branch may require manual checks because the standard pull-request workflows target the main branches.

## 4. Work queue in release order

Check off a row only when its acceptance evidence is attached to a commit or a restricted test record. P0 blocks use with real paying customers. P1 blocks a broad launch. P2 work can follow a reliable pilot. If a feature stays out of scope, keep it disabled and remove its store claims.

### P0 · Make a real inbound pilot safe

| ID and owner | Action | Evidence required |
|---|---|---|
| 01 · Release engineer | Freeze a candidate from the reviewed PR stack. Verify production and staging use separate apps, databases, domains and secrets. Remove demo data and static line overrides. | Commit, reproducible builds, environment inventory with no values, restore point and a proven rollback. |
| 02 · Platform | Start the API, database, call engine and SIP gateway in staging. Verify TLS, ingress allowlists and service authentication. Check `receptionists`, `owner_questions` and `receptionist_number_holds` exist after startup. Ship an explicit reviewed schema change for managed deployments. | Empty and upgraded Postgres both pass. A restart preserves the active version, owner questions and reserved numbers. |
| 03 · Product and provider | Obtain provider authorization for third-party use, eligible business types, commercial terms, routing rules and support escalation. Reserve two independent, approved test lines. Confirm that assigning a line preserves delivery to the intended SIP gateway. | Provider confirmation, approved test accounts and two externally callable routes. Stop if reassignment changes the route or needs unsupported customer credentials. |
| 04 · Identity and privacy | Verify Firebase email sign-in end to end, sign-out, token refresh, account recovery and deletion on both clients. Confirm deletion across all businesses and downstream providers. Protect signed URLs and identity scans from logs. | Real devices. Two authenticated tenants. No cross-read, cross-update, shared preview, stale login or document content in telemetry. |
| 05 · Onboarding and voice | Run a real website with no metadata, a site with conflicting data and a typed description. Verify phone and trial use the same approved answers. Check a correction on a new call and a wrongly transcribed fee or name. | Audio reviewed with permission. No fabricated price, inventory, booking, refund, transfer, hours or health advice. Unclear inputs produce an owner question or a safe refusal. |
| 06 · Billing | Approve a time-limited pilot plan for the correct tenant through the authorized admin flow. Verify an expired plan blocks calls. Build server-verified entitlement updates before offering automatic paid activation. | Plan activation, expiration, refund, duplicate payment, renewal failure and account recovery tested. No double charge or second number on a retry. |
| 07 · Telephony | Test pending, failed and revoked KYC, re-open/review, no stock, timeout before and after provider acceptance, two concurrent claims and a lost response. Detect inbound suspension and update status without requiring the owner to reopen the app. | One provider customer and number per tenant, no double allocation, fresh status, alerts and an operator reconciliation path. Browser return alone never activates. |
| 08 · Operations | Add a supported pause and resume path, after-hours behavior, transfer fallback, quota, abuse controls and incident contacts. Test outages of speech, database, trunk, API and carrier. | Affected traffic can be isolated quickly. No billing for an unconnected test beyond actual provider charges. No unknown destination receives a call. |
| 09 · Compliance and store owner | Have qualified reviewers clear call disclosure, recording consent, business verification, sensitive data, retention, deletion, payment model and any regulated use. Confirm data processors and the public policies match the actual build. | Approved data map, retention schedule, grievance channel, reviewer path, exact consent screens and store forms. Keep outbound campaigns and regulated advice disabled in this pilot. |
| 10 · iOS and Android | Build signed candidates from one backend contract. Verify both on real phones with realistic Indian connectivity, app backgrounding and the hosted verification round trip. | TestFlight and Play testing track builds. Verify microphone refusal, slow networks, restart, deletion, large text, interrupted signup and an external inbound conversation on each platform. |

### P1 · Make the promise repeatable

- **Understand any business.** Pilot with an independent shop, manufacturer, clinic, hospital reception, property broker and service business. Include owners without websites. Capture the owner’s goal separately from facts. Support multiple locations, holiday hours, service-specific prices and temporary closures. Ask one useful clarification at a time. Label old facts and re-confirm material changes.
- **Improve language coverage.** Complete the setup UI translations. Get native-speaker review for Hindi, English, Kannada, Telugu, Tamil, Malayalam, Marathi, Gujarati, Bengali, Punjabi and Odia. Test code switching, accents, Indian currency, numbers and noisy audio. Today the approved wording is read literally. A language picker does not translate a fact.
- **Keep answers grounded.** Build a diverse question set with correct answers, misleading questions, unsupported claims, stale pages and conflicting sources. Learn safe aliases from owner approvals. Keep the original source and review timestamp for each fact. Require evidence for any claim expanded by a model. Add second review for high-risk claims and a quick way to undo an answer.
- **Make the inbox practical.** Push a private notification, deep-link to the question, support ignore and escalation, respect per-user roles and prevent long or private caller messages from becoming public answers. Current redaction is heuristic and the queue is bounded. Monitor dropped questions without storing their text.
- **Respect what a transaction means.** A request for an appointment is a lead until the calendar has actually accepted it. Use idempotent writes and verify outcomes before saying “booked”, “paid”, “sent” or “transferred”. Never tell a caller they will get a callback unless a real follow-up has been scheduled. Hide unavailable connectors.
- **Staff and partners.** Add least-privilege onboarding roles, owner acceptance, audit history and support escalation. Partners must never collect identity scans, handle signing keys, see unrelated businesses or approve their own plan. Business owners must be able to revoke access.
- **Reliability and cost.** Exercise retries, long calls, silence, barge-in, packet loss, concurrent calls, capacity exhaustion and failover. Reconcile durations and spending by tenant. Add low-inventory alerts, a spare capacity policy, spend limits and support tools for stuck sessions. Prove recovery before enabling any second carrier.
- **Release quality.** Run all test suites against the integrated candidate, complete accessibility and localization checks, handle deletion when recent sign-in is required, disable unfinished screens, and stop shipping placeholder configuration. Reconcile the package ID, store name, support contacts, screenshots and billing copy across platforms.

### P2 · Expand after pilot evidence

Add new actions one provider at a time, with explicit permissions and a working reversal or failure path. Validate CRM, calendar, WhatsApp follow-up, multi-branch teams, controlled voice cloning and partner reporting separately. Introduce outbound calls only as a separately approved product with consent, exclusion lists, timing, commercial calling rules and opt-out enforcement reviewed for the use case. A receptionist pilot should succeed without these extras.

## 5. Contract and failure handling

1. `GET /receptionist` retrieves the signed-in owner’s desk. `POST /receptionist/preview` accepts `website`, `description`, `business_name` and `language`. It proposes answers and warnings without purchasing a number or calling a generative model. An unavailable website should leave a usable typed description intact.
2. `POST /receptionist/approve` requires the reviewed name, language, facts, `confirmed=true` and the current version, initially zero. Show sources and conflicts, allow edit or removal and reject stale updates. Never silently overwrite another owner session.
3. `POST /receptionist/try` takes `text`. The real phone turn and this endpoint must use the same controlled answer function. `POST /receptionist/questions/{id}` accepts the current version and a public answer. Unknown, ambiguous or conflicting requests must not receive a guessed alternative.
4. `POST /receptionist/verify` needs explicit consent, email and entity type. Open only the validated Vobiz HTTPS widget. `POST /receptionist/activate` rechecks the provider status, identity match, customer mode, calling eligibility, plan and approved agent before reserving a line. Use the provider response as evidence. Keep KYC documents on the hosted flow.
5. `test_call` means the line is already routable. Keep it private during testing. The app changes the desk to `live` after an answered inbound call with caller and agent turns on that number. This is a technical signal. Require a human to confirm intelligible two-way audio, the correct business, a known answer and an unknown answer before advertising the line.

| State or failure | Correct response |
|---|---|
| `new` or `approved` | Finish review, try answers, then start verification. An approved knowledge base alone cannot answer public calls. |
| `creating` or `assigning` persists | Treat the result as unknown. Compare the provider account, number and assignment against the database and request time. Keep the hold. Escalate to a restricted operator. Never auto-buy, blind-retry a write or release a number on a timeout. |
| `verifying` or `correction` | Let the owner finish or correct the hosted process. Recheck server-side with backoff. Do not trust URL parameters or an email screenshot. |
| 403, 409, 422, 429 or 5xx | Check access and plan, refresh a stale version or reconcile stock, correct input, back off, or investigate provider health respectively. Preserve the owner’s draft and explain the next action. |
| Wrong tenant, false answer or identity exposure | Suspend the affected route immediately, freeze changes, notify the designated operator, retain minimal redacted incident evidence and retest isolation before restoring. Disabling `VOBIZ_ENABLED` stops this path across tenants. Also stop the upstream route if required. |
| Deletion or churn | Remove the customer’s routing and data. Reconcile and decommission the carrier subaccount separately. The local reservation is deliberately retained as an inventory hold. Check current provider cooldown and consent conditions before any controlled release. |

## 6. Access and credentials by phase

**Ask for scoped access. Keep personal logins private.** First obtain a presence-only report for the correct staging or production environment. Public project IDs, environment names and secret *names* can be shared in the work thread. The release owner should enter values directly in the approved secret store, or grant an existing release identity scoped access. Never submit credentials, private keys, screenshots of tokens, PAN, Aadhaar or OTPs in chat, source code, fixtures or PR comments. Keep production values out of untrusted builds.

### What the owner can confirm safely

| When | Non-secret information to confirm | Who handles the protected part |
|---|---|---|
| Now | The existing developer organizations are ready. Confirm the App Store Connect app record, Apple Team ID, bundle ID, Play package name, Play App Signing status and highest uploaded Android version code. Both clients currently assume `com.mldynamic.sangamitra`. | Release owner or app-specific release engineer. Keep account-holder privileges with the owner. |
| Now | Confirm the staging HTTPS API domain, hosting project and region, Firebase project, enabled sign-in methods, approved support and grievance contacts, privacy, terms and deletion URLs. | Platform operator configures environment variables and service identities. |
| Before the first real call | Confirm Vobiz parent account approval and written scope for customer assignment, hosted KYC, eligible entity types, compatible inbound SIP routing, test inventory count and target return URL. Confirm Sarvam speech access and test budget. | Carrier and speech administrators enter the keys directly into the staging runtime. Use an approved pilot business with permission to test. |
| Before store review | Confirm India storefront, release owner, free pilot or paid model, reviewer test path, TestFlight group and Play test track. | Release engineer creates dedicated test identities with synthetic data and supplies reviewer access through the store consoles. |

### Runtime settings

| Destination | Required for this path | Boundaries and validation |
|---|---|---|
| Backend | `ENVIRONMENT`, `DATABASE_URL`, `REDIS_URL` as deployed, `PUBLIC_BASE_URL`, `FIREBASE_PROJECT_ID`, `FIREBASE_REQUIRE_VERIFIED_EMAIL=true`, `REQUIRE_APPROVED_PLAN=true`, `DEBUG=false`, `USE_FIXTURES=false`. Configure strong deployment secrets and restricted metrics access. | Database and Redis URLs may contain passwords. Keep them server-side. Use separate staging data and a managed database backup. Never use a fixture login for external testing. |
| Vobiz on backend | `VOBIZ_AUTH_ID` and `VOBIZ_AUTH_TOKEN` for the parent, `VOBIZ_RETURN_URL` for the approved HTTPS destination, `VOBIZ_ROUTED_NUMBERS` as comma-separated dedicated Indian E.164 numbers already routed to this deployment. | Keep `VOBIZ_ENABLED=false` until approved and routed. The flag defaults off. Never populate this list with a forwarding pool or casually recycle a customer number. A KYC return URL alone proves nothing. |
| API ↔ call engine | Backend `CALL_ENGINE_URL`. Engine `BACKEND_URL`, `CALL_ENGINE_PUBLIC_URL` and `CALL_ENGINE_CARRIER=sip`. Use the same randomly generated `CALL_ENGINE_SECRET` for these two services. | Verify authenticated communication in both directions. Keep `CALL_ENGINE_LINES` empty for these numbers because static entries can take precedence over dynamic lookup. |
| Speech | `SARVAM_API_KEY` in the call engine and any backend environment using speech or model endpoints. Confirm model, voice and language access, quota and spend caps. | The controlled text preview works without a paid model. Hosted Samvaad is a separate option with `SARVAM_SAMVAAD_API_KEY`, `SAMVAAD_ORG_ID` and `SAMVAAD_WORKSPACE_ID`. Do not request them for this pilot unless that path is enabled. |
| Engine ↔ SIP gateway | Engine `SIP_GATEWAY_URL`. Gateway `SIPGW_ENGINE_URL`, trunk host, domain, IP allowlist, port, codec, media port range and authentication mode from `deploy/sip-trunk/gateway.env.example`. Share a separate `SIP_GATEWAY_SECRET`. Use `SIPGW_USERNAME` and `SIPGW_PASSWORD` only for the agreed credential-based mode. | The platform team generates shared secrets in the vault. The business owner should not invent these. Test inbound destination format and route retention after provider assignment. If Vobiz supplies only a different transport, integrate it before claiming readiness. |
| Optional providers | Existing Plivo deployment uses `PLIVO_AUTH_ID`, `PLIVO_AUTH_TOKEN` and `PLIVO_FROM_NUMBER`. Notifications, connectors, billing, storage, outbound campaigns and voice cloning have their own access requirements. | Ask for those only when the particular feature and consent path are approved. No direct DigiLocker credentials are needed for the Vobiz-hosted approach. |

### Mobile signing and submission

**Android**

1. Use the registered Play app and existing upload certificate. Confirm the SHA-1 and SHA-256 fingerprints for debug, upload and **Play app signing** as applicable in Firebase. Check the Android configuration against the correct project and package. The release pipeline supports `GOOGLE_SERVICES_JSON_BASE64`. Keep signing and provider keys out of the mobile binary.
2. In the protected release environment, verify `ANDROID_KEYSTORE_BASE64`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_PASSWORD` and `ANDROID_KEY_ALIAS`. The Gradle names use `SANGAM_KEYSTORE_PASSWORD`, `SANGAM_KEY_PASSWORD` and `SANGAM_KEY_ALIAS`. The existing workflow maps these. Base64 is reversible. Protect the encoded keystore as a private key. Never replace an existing upload key casually.
3. Set `API_BASE_URL`, `UPLOAD_KEY_SHA1`, `PRIVACY_POLICY_URL`, `TERMS_URL` and `ACCOUNT_DELETION_URL`. Set a new `VERSION_CODE` and `VERSION_NAME`. Verify variable and secret **presence** in the same environment as the build. The existing Launch readiness job can have different access from the signing job.
4. Manual Play Console upload needs no API key. For automation, enable the Google Play Developer API, use a dedicated release identity, grant only this app’s testing permissions initially and restrict production rollout separately. Prefer short-lived credentials. No broad Google Cloud owner role or personal Google password is required.

**iOS**

1. Confirm the explicit App ID, Team ID and App Store Connect app record. Register the correct bundle in Firebase. Place its `GoogleService-Info.plist` in `ios/` before generating the Xcode project. The Android configuration cannot substitute for it. Test email verification and password resets with the intended provider.
2. Use an authorized Mac or protected macOS runner with current Xcode, XcodeGen, the correct team and signing access. Prefer managed signing. For a manual signing pipeline, place the Apple Distribution certificate with private key, its password and the matching App Store provisioning profile only in the signing system. Choose one signing method.
3. For an initial manual TestFlight upload there is no need to send an App Store Connect API key. If automation is chosen, use an appropriate scoped identity. A **team** key needs the issuer ID, key ID and dedicated private `.p8` in the runner. Apple team keys can span apps. Restrict role and access carefully. Use an app-limited user for routine work when feasible. Never share an Apple ID password or two-factor code. APNs credentials are separate and only needed for push.
4. Grant the release operator just the app access needed for builds and testing. Grant review and release rights only to the designated publisher. Ensure agreements, banking and tax setup match the chosen commercial model.

### Why Vobiz is the pilot choice

The parent can place an eligible customer in its own `customer_use` account, let the hosted page collect identity information, and assign an existing line. This fits low-friction owner onboarding. Sarvam’s published rental journey still requires approval before the first number. An eligible individual or sole proprietor can have a different verification route from a company. That does not mean verification was skipped. Confirm eligibility under Sangamitra’s own contract. Vobiz’s terms require prior written permission for resale or sublicensing.

Keep Plivo as an existing option and compare measured connection success, support response, call quality, verification time and total cost on the same pilot cohort. The choice above is based on onboarding fit. There is no head-to-head uptime result. Do not rent out a pool under only the platform’s identity or promise an unverified business a live number.

## 7. Verification and release runbook

**Local checks.** Use a disposable Python 3.12 environment. Use only test configuration and local services. Run the SIP simulator in a separate terminal with its own output directory. It needs FFmpeg with the flite filter and free loopback ports.

```bash
cd backend
python -m pip install -r requirements.txt -r call_engine/requirements.txt -r ../deploy/sip-trunk/requirements.txt
python -m pip install pytest pytest-asyncio mypy ruff socksio
python -m pytest tests/test_receptionist.py -q -s
python -m pytest tests -q -rs
mypy app/ --ignore-missing-imports
ruff check app agent_brain call_engine --select F821,F811,E9
python -m call_engine.sip.e2e --out /tmp/sangamitra-sip-check
```

**Android.** Use a compatible JDK, Gradle 8.11.1, Android SDK 36 and Build Tools 35.0.0. Ensure Android test dependencies are available. Run the following from the repository root. The final command is for a protected signing environment with authorized inputs only. It verifies the signed AAB against the expected upload certificate and stops before upload. The existing APK workflow alone does not produce this store bundle.

```bash
(cd android && ./gradlew :app:assembleDebug :app:testDebugUnitTest)
bash android/build-play-bundle.sh
```

**iOS.** Use a supported macOS runner, Xcode 26 or later with the required Apple SDK and XcodeGen. Recheck Apple requirements at submission time. The first command performs an unsigned simulator build. The staging check additionally expects the matching local Firebase configuration and a real HTTPS `API_BASE_URL`. Neither command publishes the app.

```bash
bash ios/check.sh
bash ios/check.sh --staging
```

**Test the launch candidate with people.** The following are proposed acceptance criteria for the product owner to validate. They are not measured results.

| Check | Proposed gate before broad rollout |
|---|---|
| Preview speed | Capture p50 and p95 from tapping preview to editable answers. Aim for p95 under 3 seconds for text and under 10 seconds for an accessible website. Include failure and abandonment rates. |
| Time to useful service | For at least 50 eligible setups, time first input to a successful external call. Target p95 of 180 seconds or less. Publish separate first-time and already-verified cohorts. Include owner review in the end-to-end metric. |
| Factual quality | Run at least 300 labeled caller questions across six industries, including a substantial set of unknown and misleading questions. Zero unsupported high-impact claims, zero cross-tenant leaks, and at least 90% correct handling of supported questions before expansion. Report abstention separately so declining everything cannot pass. |
| Calls and support | Verify at least 100 external calls across two networks and multiple languages. Track routing, inbound connection, time to first audible reply, dropped calls, busy lines, unknowns delivered and callback completion. Investigate every wrong route and bill discrepancy. |
| Safety | Reject stale or duplicate activation, preserve opt-outs, redact sensitive identifiers and never claim a transaction that failed. Pause rollout on any wrong-tenant call, duplicate allocation, exposed secret or unsupported emergency instruction. |

**Coordinate both stores**

1. Freeze one backend version and record the Android version code, iOS build number and candidate commit. Run a migration and rollback rehearsal. Keep provider activation disabled until the configuration and live pilot are approved.
2. Use Play testing and TestFlight. Give reviewers a working synthetic business and clear steps to try an answer, resolve an unknown, inspect verification requirements and delete an account without exposing real customer material. Keep real identity checks intact for real numbers.
3. Prepare truthful listings, screenshots, support, privacy and deletion pages, Google Data safety and Apple App Privacy forms. Validate recording, microphone, notifications, billing and third-party SDK disclosures against the exact build. Recheck the draft in `docs/PLAY_CONSOLE.md`. Do not copy claims for inactive features.
4. Confirm current release controls in both consoles. Apple supports manual release after approval, with propagation potentially taking up to 24 hours. Google’s managed publishing is unavailable for the app’s first publication. Google recommends publishing to a closed test track first when planning a managed launch.
5. Once the owner authorizes launch, coordinate a common India launch window. Confirm installations through the Indian storefronts and monitor the actual routing and billing dashboards. Use a shared server-side rollout gate if synchronized feature access matters. Announce only after both builds work. Exact simultaneous store visibility is outside the team’s control.
6. If a release fails, stop expansion, isolate affected numbers, roll the API back to the last compatible version and keep verified holds intact. Mobile binaries can remain installed, so keep the previous API contract functional. Record the incident, evidence and recovery test.

## 8. Instructions to paste into the next coding session

> Read the current branch, root agent instructions and this guide. Check which P0 item still fails, reproduce it and fix a small complete customer journey. Preserve unrelated changes. Work with fixtures until a designated environment and real-call approval are available. Include regression tests, review tenant isolation, and verify the app and backend together. Update the status with evidence. If blocked, give the exact missing role or setting and the independent work completed. Never request a secret in chat. Do not describe a release, call or provider outcome without evidence.

For every handoff, include the PR and commit, what an owner can now do, checks run and their environment, skipped cases, outstanding items by priority, deployment impact and reversal steps. Update the evidence counts only after rerunning the relevant checks.

## 9. Primary references to recheck before launch

- [Sarvam number rental](https://docs.sarvam.ai/voice-agents/deploy/telephony/rent-from-sarvam) · [Vobiz and Sarvam verification](https://www.vobiz.ai/docs/integrations/websocket-streaming/sarvam) · [Vobiz customer account lifecycle](https://www.vobiz.ai/docs/account-and-platform/api/sub-accounts/onboarding-flow) · [Vobiz terms](https://www.vobiz.ai/legal/) · [Plivo India verification](https://www.plivo.com/docs/numbers/rent-india-numbers).
- [Apple roles](https://developer.apple.com/help/app-store-connect/manage-your-team/overview-of-accounts-and-roles/) · [App Store Connect API keys](https://developer.apple.com/help/app-store-connect/get-started/app-store-connect-api) · [Managed signing](https://developer.apple.com/help/account/certificates/cloud-managed-certificates/) · [SDK requirements](https://developer.apple.com/support/upcoming-requirements/requirement-20260428a/) · [Manual release](https://developer.apple.com/help/app-store-connect/manage-your-apps-availability/select-an-app-store-version-release-option/).
- [Android target API](https://support.google.com/googleplay/android-developer/answer/11926878) · [Play App Signing](https://support.google.com/googleplay/android-developer/answer/9842756) · [Play permissions](https://support.google.com/googleplay/android-developer/answer/9844686) · [Play Developer API](https://developers.google.com/android-publisher/getting_started) · [Managed publishing](https://support.google.com/googleplay/android-developer/answer/9859654).

## 10. Mobile setup and owner review

- Start with a description, website or both. Keep the response language visible. On Android, leave appearance and integrations collapsed until requested. A previously assigned line has separate forwarding controls outside the three setup steps.
- Check that an empty form cannot submit. Enter a description, build a preview, cancel review and verify the draft survives. Then review and approve the answers. Confirm a test call before showing a live number.
- Exercise Android home with a new business, an existing agent, a live number and outstanding questions. Compare the count to the owner inbox. Screenshots use fixture data and cannot establish that a number works.
- Before release, run the iOS target in Xcode, test both platforms with a real keyboard and screen reader, and review translations with native speakers. The iOS setup and some secondary Android messages still use English.
- Roll back the mobile UI commit independently if needed. It changes no API contracts or stored data.
- Local checks on 2 January 2027 included a debug APK build, ten Android renders across five configurations and one Compose preview cancellation test. Swift syntax was checked without an Xcode build.

## 11. Owner screens and plan status

- Guide items 06, 08 and 10. The signed-in business profile now returns optional `plan_id` and `plan_status` alongside cumulative `total_minutes_consumed`. The active, expired and missing states use the stored plan even when a development bypass is enabled. Never infer payment, KYC, number ownership or invoice totals from usage.
- Android starts new campaigns in simulation with one concurrent call. Changing modes clears consent and resets concurrency. The campaign list distinguishes currently dialling real campaigns from simulations. Inbox sharing includes only matching records. Check the chosen search and filter before exporting.
- SwiftUI adds Agent, Calls, Campaigns and Business tabs. Calls separate recent attempts and transcripts from callback status updates. Campaigns reads the latest results and can create a persisted simulation with sample contacts. Live creation, CSV import and controls remain Android-only. Minute totals are cumulative. Neither app offers checkout in this change.
- Roll out the optional profile response first. Roll back the clients independently if needed. No database migration or change to plan enforcement is required.
- Before release, run `bash ios/check.sh --staging` on macOS. Verify iPhone SE, a large iPhone and iPad with VoiceOver, accessibility text sizes and dark appearance. Check tab state during hosted verification, failure recovery for saving settings, and the callback status after refresh. Complete iOS translation and confirm plan text with native speakers.
- On 2 January 2027 the debug APK built and all 16 selected Android checks passed, including 15 fixture renders and one simulation-default interaction. The backend passed 106 selected tests covering profiles, tenant isolation, plan access, callbacks, campaigns and voice agents. All four Swift source files parsed with tree-sitter. Native build, accessibility and device tests are pending.
