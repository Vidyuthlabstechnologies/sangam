# Sangam (Sangamitra) — Autonomous Multilingual Voice Agents & AI Coordination Platform

Sangam powers **Sangamitra**, an autonomous multilingual voice-agent and AI-native coordination platform built for Indian businesses. Businesses compile a voice agent from a website, description, or document, verify their business identity, activate a charge-first plan through Google Play or the Apple App Store, receive a dedicated 080 business phone number via Vobiz, connect external apps via Composio, and orchestrate workflows, multi-party approvals, vendor qualification, and TRAI-compliant bulk AI calling campaigns across Indian languages and regional dialects.

## Key Capabilities

- **Autonomous Voice Agents & Own Call Engine**: Outbound and inbound AI calls powered by **Sarvam AI** (STT, TTS Bulbul voices, `sarvam-105b` / `sarvam-30b`), **Vobiz** self-serve telephony & KYC identity checks, direct SIP trunking, and **Samvaad** voice agents.
- **Indian Languages, Regional Dialects & Voice Cloning**: 10+ Indian languages with regional dialect packs (`backend/app/core/dialects/`) and Sarvam Instant Voice Cloning with spoken-consent verification (`backend/app/core/voices/`).
- **Charge-First Store Billing & Refund Enforcement**: Compiling an agent is free; paid AI, agent previews, live calls, campaigns, and phone number provisioning require an active **Google Play** or **Apple App Store** purchase (`pilot` 7-day one-time pack, `personal`, `vyapar`, `udyog`, `enterprise`) with server-side receipt verification, purchase-date anchored one-time expiry (no replay extension), hourly Google Play voided-purchase syncing (via `/campaigns/tick`), and signed **App Store Server Notifications v2** (`POST /billing/apple/notifications`).
- **App Connectors (Composio)**: Per-business OAuth connections and per-agent tool actions (Google Calendar, Sheets, Zoho, WhatsApp, etc.) executed live or post-call.
- **Workflows, Approvals & Vendor Qualification**: First-class workflows (`initiation → approval → execution → verification → settlement` + `exception`) with approval-gated transitions and completion (`backend/app/core/approval_gate.py`), multi-party approvals (`any` / `all` / `threshold`) with escalation and rejection re-approval rules, verified actor handoffs, SLA-bound waiting events, AST-sandboxed condition evaluation, and Sarvam Vision regulatory document extraction for vendor onboarding.
- **Bulk AI Calling Campaigns & India Compliance**: Parallel dialling paced to a goal with TRAI calling-hour guards (09:00–21:00 IST), DLT entity/header checks, per-business DND lists, and DPDP Act 2023 retention & account deletion controls.
- **Shared Cross-Instance Rate Limits & Hardening**: Per-account paid AI, STT, test-call, verification-code, and identity-check limits are counted in Postgres (`rate_counters` table) so they hold across Cloud Run instances; general HTTP flood limits stay in-process (or share Redis when `REDIS_URL` is configured). Backend and call-engine containers run as non-root users, and HTTP responses include browser security headers.
- **MCP & GovStack Interop**: Built-in Model Context Protocol servers (`github`, `sap`, `slack`) and GovStack-compatible building-block endpoints.

## Repository Structure

```text
sangam/
├── backend/
│   ├── app/              # FastAPI backend (voice agents, billing, refunds, workflows, approvals, vendors, dialects, connectors)
│   ├── call_engine/      # Real-time calling engine (Vobiz / Plivo / Pipecat / Sarvam / SIP)
│   └── tests/            # Pytest async test suite (hermetic SQLite + fixture mode)
├── android/              # Jetpack Compose (Material 3) Android app (com.mldynamic.sangamitra)
├── web/                  # React 19 + React Router 7 + Tailwind + shadcn/ui dashboard (Firebase Hosting)
├── deploy/
│   ├── cloudrun/         # Cloud Run + Cloud SQL (Mumbai / asia-south1) deployment scripts
│   ├── launch/           # One-step launch manifest (launch.json), smoke tests, rollback & monitoring
│   ├── sip-trunk/        # Direct operator SIP trunk gateway
│   ├── sip-bridge/       # SIP bridge configuration
│   └── cloudflare/       # Static legal site deployment
├── k8s/                  # Kubernetes manifests (backend, Redis, Temporal, ArgoCD-ready)
├── sdk/
│   ├── python/           # Python client SDK
│   └── typescript/       # TypeScript client SDK
├── site/                 # Public legal pages (privacy, terms, account deletion)
├── fieldos_sales/        # Standalone FieldOS AI sales agents
└── .github/
    ├── workflows/        # CI, Android builds, CodeQL Advanced, Security Scanning, launch readiness
    └── dependabot.yml    # Automated weekly dependency updates
```

## Quick Start

### Prerequisites

- **Python 3.12+**
- **Node.js 20+** (for `web/` and `deploy/cloudflare/`)
- **Docker + Docker Compose** (optional, for full local stack with Postgres, Redis, RabbitMQ, Temporal)
- **Android Studio / JDK 17+** (for `android/`)

### Backend (Local Development)

```bash
cd backend
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp ../.env.example .env
python -m uvicorn app.main:app --reload
```

Interactive OpenAPI docs are available locally at `http://localhost:8000/docs` (automatically disabled when `ENVIRONMENT=production`).

> **Fixture Mode**: When `USE_FIXTURES=true` (or provider keys are omitted locally), Sarvam, store billing (`fixture:<product_id>:<nonce>`), and telephony return deterministic canned responses so development and tests incur zero live spend.

### Running Tests, Lint, and Type Checks

Tests run hermetically against SQLite with fixture mode enabled—no external services required:

```bash
cd backend
pip install ruff mypy pytest pytest-asyncio pytest-cov httpx
pip install -r call_engine/requirements.txt -r ../deploy/sip-trunk/requirements.txt

ruff check app/ --select F821,F811,E9
mypy app/ --ignore-missing-imports
pytest tests/ -v
```

### Full Local Stack (Docker Compose)

```bash
docker-compose up -d
```

Starts PostgreSQL, Redis, RabbitMQ, Temporal, and the Sangam backend.

### Web Dashboard

```bash
cd web
npm ci
npm run dev       # Vite dev server
npm run lint      # ESLint
npm run build     # tsc -b && vite build
```

### Android App

Open `android/` in Android Studio or build from CLI:

```bash
cd android
./gradlew assembleDebug
```

## API Surface

All routes are served at the root and aliased under `/api/v1/...`:

| Domain | Prefix | Highlights |
|--------|--------|------------|
| Health & Readiness | `/health`, `/ready`, `/metrics` | Liveness, DB/Redis readiness, token-gated Prometheus metrics |
| Auth & Onboarding | `/auth`, `/onboarding`, `/phone` | Firebase Auth / Zitadel OIDC, agent compilation, business KYC & Vobiz number setup |
| Store Billing & Refunds | `/billing` | `GET /plans`, `GET /me`, `POST /play/verify`, `POST /apple/verify`, `POST /apple/notifications`, `POST /provision-number` |
| Voice Agents & Calls | `/agents`, `/voice-agents`, `/lines`, `/calls`, `/campaigns` | Agent builder & versioning, live voice proxy, Vobiz/SIP lines, TRAI-compliant bulk campaigns & hourly Play refund sync |
| Speech, Voices & Dialects | `/ai`, `/voice`, `/voices`, `/dialects`, `/ws`, `/ws/voice` | Plan-gated Sarvam STT/TTS/LLM/Vision, per-user socket cap & DB-backed STT limits, consented voice cloning, regional dialect packs |
| Connectors | `/connectors` | Per-business Composio OAuth connections & per-agent actions |
| Workflows & Approvals | `/workflows`, `/approvals`, `/coordination`, `/autonomous` | Approval-gated phase transitions & completion (`409` while pending), multi-party approvals, verified handoffs |
| Vendors & GovStack | `/vendors`, `/govstack`, `/mcp`, `/capabilities` | Plan-gated regulatory licence OCR extraction, qualification workflows, MCP tool execution |
| Legal | `/legal` | Public privacy policy, terms of service, and DPDP account-deletion pages |

## Deployment (Google Cloud Run — Mumbai `asia-south1`)

Production runs on **Cloud Run + Cloud SQL Postgres** in `asia-south1` using `deploy/launch/launch.ps1` and `deploy/cloudrun/deploy.ps1` (secrets live in Google Secret Manager; manifest in `deploy/launch/launch.json`):

```powershell
# Inspect required secrets (values are never printed)
pwsh -File .\deploy\launch\launch.ps1 -Check

# Store missing keys in Secret Manager
pwsh -File .\deploy\launch\launch.ps1 -Keys

# Deploy staging -> smoke test -> production candidate -> shift traffic
pwsh -File .\deploy\launch\launch.ps1
```

Notes for production setup:
- Paid AI, STT, test-call, and verification rate limits are shared across Cloud Run instances via Postgres (`rate_counters`). Optionally configure `REDIS_URL` (`sangam-redis-url` in Secret Manager) to also share general HTTP flood limits across instances.
- Grant the Google Play service account **View financial data** permission so the hourly voided-purchase sync on `/campaigns/tick` can end refunded plans.
- Configure App Store Connect **App Store Server Notifications (Version 2)** to `https://<backend>/billing/apple/notifications`.

For Kubernetes deployments:

```bash
kubectl create namespace sangam
kubectl apply -f k8s/ -n sangam
```

## CI, Security & Pre-Launch Checklist

While this repository is public during pre-launch development, GitHub Actions and GitHub Advanced Security run continuously on every push, PR, and weekly schedule:

- **CI (`.github/workflows/ci.yml`)**: Ruff bug checks, `mypy`, full `pytest` suite with coverage, Docker image build, and Web lint/build.
- **Android (`.github/workflows/android.yml`)**: Debug/release APK & Play AAB builds.
- **CodeQL Advanced (`.github/workflows/codeql.yml`)**: Static analysis across Python, JavaScript/TypeScript, Java/Kotlin, C/C++, and Actions with Copilot Autofix.
- **Security Scanning (`.github/workflows/security.yml`)**: PR Dependency Review, Bandit Python SAST (SARIF), Gitleaks secret scanning, `pip-audit`, and `npm audit`.
- **Dependabot (`.github/dependabot.yml`)**: Grouped weekly dependency updates for Python, npm (`web` & `deploy/cloudflare`), Gradle, Docker, and GitHub Actions.
- **GitHub Secret Protection**: Secret scanning, Push protection, and Private Vulnerability Reporting enabled.

### Before Play Store / App Store Launch

1. Switch the repository visibility to **Private** before public store release.
2. Confirm `ENVIRONMENT=production`, `USE_FIXTURES=false`, `BILLING_ENFORCE=true`, and `REQUIRE_APPROVED_PLAN=true`.
3. Build and deploy the call engine container image alongside the backend.
4. Confirm Google Play **View financial data** permission and App Store Connect Server Notifications v2 URL (`https://<backend>/billing/apple/notifications`).
5. Verify all credentials (Sarvam, Vobiz, Play service account, Apple App Store key, JWT and Vobiz encryption secrets) are freshly issued and stored only in Secret Manager.

## License

See repository settings / operator terms (`M L Dynamic Solutions Private Limited`).
