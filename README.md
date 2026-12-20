# VitalOptima – Hospital Command Center

**VitalOptima** is an AI-assisted hospital operations intelligence, mathematical resource optimization, and HL7 FHIR interoperability platform. It enables hospital administrators, bed managers, admission officers, doctors, and nurses to track real-time bed occupancy, execute atomic admissions and discharges, coordinate mass-casualty surge playbooks, validate demand forecasts with conformal uncertainty intervals, optimize 7-day nurse rosters, and exchange inpatient data over **HL7 FHIR R4**.

> [!IMPORTANT]
> **Clinical Decision Support Boundary:** VitalOptima is strictly an administrative and operational decision-support platform. It does **not** perform autonomous medical diagnosis, clinical triage, or treatment. All algorithmic recommendations, optimization plans, and 6-hour discharge predictions require confirmation by authorized hospital staff before clinical action is taken.

---

## Table of Contents

1. [Why VitalOptima?](#1-why-vitaloptima)
2. [Requirements Traceability Matrix (R1–R5 & NFR)](#2-requirements-traceability-matrix-r1r5--nfr)
3. [Key Features](#3-key-features)
4. [How the System Works](#4-how-the-system-works)
5. [HL7 FHIR R4 Integration](#5-hl7-fhir-r4-integration)
6. [Technology Stack](#6-technology-stack)
7. [Project Architecture](#7-project-architecture)
8. [Database and Data Flow](#8-database-and-data-flow)
9. [Installation and Setup](#9-installation-and-setup)
10. [How to Use VitalOptima](#10-how-to-use-vitaloptima)
11. [Testing and Performance Verification](#11-testing-and-performance-verification)
12. [Repository Structure](#12-repository-structure)
13. [Future Scope](#13-future-scope)
14. [Contributing and License](#14-contributing-and-license)

---

## 1. Why VitalOptima?

Hospitals manage rapidly shifting patient arrivals, uneven ward occupancy, strict nurse-to-patient acuity ratios, and sudden emergency surges. Manual spreadsheets and siloed dashboards cause:

- **Delayed bed assignments & ED bottlenecks** when compatible beds and isolation units are not matched quickly.
- **Race-condition double bookings** when concurrent staff admit patients to the same bed.
- **Unbound solver latency or silent fallbacks** when scheduling algorithms lack hard time budgets or honest status reporting.
- **Disconnected clinical feeds** when external EHR/FHIR encounters are not safely synchronized with local bed inventory.

VitalOptima unifies **live transactional bed management**, **Google OR-Tools MILP & CP-SAT optimization**, **zero-leakage conformal forecasting**, **HL7 FHIR R4 synchronization**, and **defense-in-depth RBAC security** in a single command center.

---

## 2. Requirements Traceability Matrix (R1–R5 & NFR)

| Track | Implemented Capabilities | Key Modules | Verification Suites |
| :--- | :--- | :--- | :--- |
| **R1: Live Bed Management & Surge Playbook** | Atomic admit/transfer/discharge, `idx_active_bed_occupancy` unique index, server-side isolation bed validation, Surge Mode & Surge Book restoration, empirical LOS-scored 6h discharge predictions (forecast-only) | `services/admission_service.py`, `services/bed_board_service.py`, `services/surge_service.py`, `ui/bed_board.py`, `ui/surge_book.py`, `ui/views/admission_workspace.py` | `tests/test_r1_surge_and_bed_validation.py`, `tests/test_admission_concurrency.py`, `tests/test_multiprocess_concurrency.py`, `tests/test_isolation_recommendations.py` |
| **R2: Forecast Validation & Nurse Rostering** | Leakage-free ML forecasts (`shift(1)`), chronological calibration holdout (`cal_fit` → `cal_eval`), ~90% split/adaptive conformal intervals with regime & horizon coverage, 3-phase lexicographic CP-SAT 7-day nurse rostering + staff what-if | `models/forecaster.py`, `models/public_forecast_validator.py`, `models/nurse_roster.py`, `models/scenario_optimizer.py`, `ui/views/r2_validation_panel.py`, `ui/views/r2_rostering_panel.py` | `tests/test_r2_validation_and_rostering.py`, `tests/test_forecast_integrity.py`, `tests/test_external_validation.py`, `tests/test_real_datasets.py`, `tests/test_scenario_optimizer.py` |
| **R3: HL7 FHIR R4 Integration** | Bidirectional `Patient`, `Location`, `Encounter` sync with HAPI FHIR, bed safety validation, `BEGIN IMMEDIATE` atomic queue claiming (`_claim_due_queue_items`), background worker, 3-retry exponential backoff, loop prevention, Bed Board `LOCAL`/`FHIR` badges | `services/fhir_client.py`, `services/fhir_sync_service.py`, `ui/views/fhir_settings_panel.py`, `scripts/seed_fhir_demo.py`, `scripts/mc3_fhir_demo.py` | `tests/test_fhir_integration.py` |
| **R4: RBAC & Admission Record Security** | `ADMIN`, `ADMISSION_OFFICER`, `NURSE`, `DOCTOR` least-privilege RBAC, FastAPI REST endpoints (`401`/`403`/`429`), PBKDF2-HMAC-SHA256 (600k iterations), brute-force lockout, rate limiting, SHA-256 hash-chained audit log | `services/auth_service.py`, `services/auth_session.py`, `services/auth_audit.py`, `services/rbac_api.py`, `ui/views/login_view.py`, `ui/views/settings_view.py` | `tests/test_r4_auth_rbac.py`, `tests/test_comprehensive_security.py`, `tests/test_audit_hash_chain.py`, `tests/test_r4_*.py` |
| **R5: Multilingual & Accessible Dashboard** | 100% English, Telugu, and Hindi translation parity, audio/voice alert cues, 360px mobile responsive layout, replayable 5-step onboarding tour | `localization/translations.py`, `services/alert_audio.py`, `services/telugu_tts.py`, `services/voice_service.py`, `ui/styles.py`, `ui/styles_sidebar.py`, `ui/onboarding.py` | `tests/test_localization.py`, `tests/test_alert_audio.py`, `tests/test_live_alert_demo.py`, `tests/test_responsive_foundation.py`, `tests/test_accessibility.py`, `tests/test_onboarding.py` |
| **NFR: Performance, Tests & Setup** | 200-bed optimization `< 10s`, backend dashboard refresh `< 3s`, `pytest --cov` across `services`, `models`, `db`, `src`, one-command startup & verification | `scripts/nfr_benchmark.py`, `scripts/benchmark_nfr.py`, `scripts/run_nfr_checks.ps1`, `start.sh`, `docker-compose.yml`, `README.md` | `tests/test_audit_remediations.py`, `tests/test_nfr_e2e_user_flow.py`, `tests/test_smoke.py` |

---

## 3. Key Features

- **Hospital Operations Dashboard:** Displays live general bed, ICU, operating suite, and staffing KPIs refreshed via 15-second Streamlit fragments (`@st.fragment`), arrival forecast charts, Before-vs-After optimization metrics, active alerts, and an embedded Live Bed Management grid.
- **Patient Admission, Transfer & Discharge:** Transactional workflows with idempotency keys, SQLite WAL + bounded busy timeouts, targeted cache invalidation (`register_operational_cache` / `invalidate_caches`), and server-side clinical isolation enforcement (`ISOLATION_CAPABLE_BEDS`, `NEGATIVE_PRESSURE_BEDS`).
- **Individual Bed Board:** Color-coded grid tracking every bed (`Available`, `Occupied`, `Maintenance`, `EVS Cleaning`, `Unavailable` / surge-held), patient details, `<= 6h` freeing badges, and `LOCAL`/`FHIR` sync status badges.
- **Department Capacity & Surge Playbook:** Tracks licensed, occupied, available, and unavailable capacity per unit; Surge Mode dynamically holds/reallocates beds, logs Surge Book playbooks, and restores capacity cleanly on deactivation.
- **Six-Hour Discharge Predictions (Forecast-Only):** Scores active admissions by `readiness_score`, `elapsed_hours`, `expected_los_hours`, and clinical notes cues (`evidence_summary`) to highlight beds likely to free within 6 hours without altering confirmed occupancy.
- **Forecasting, Optimization & 7-Day Nurse Rostering:**
  - Ridge Regression & Random Forest time-series models with split/adaptive conformal intervals calibrated strictly on a chronological holdout (`cal_fit` → `cal_eval`, zero test-set peeking), reporting `regime_coverage` and `horizon_coverage`.
  - Google OR-Tools MILP bed allocation (`SCIP`/`CBC`) and Two-Stage Stochastic MILP with residual-calibrated scenario weights (`calibrate_probabilities_from_residuals`).
  - 3-phase lexicographic CP-SAT 7-day nurse roster optimizer (`shortfall`, `workforce_activation`, `fairness`) with a shared monotonic solver deadline, leave constraints (`unavailable_nurse_days`), and staff what-if analysis.
- **AI-Powered Operational Summaries:** Natural-language Q&A and executive insights (`services/dashboard_summarizer.py`) with strict provider routing (`DeterministicProvider`, `GrokProvider`, `GeminiProvider` in `src/ai_provider.py`), calibrated telemetry, and explicit unavailable states rather than hardcoded fallback numbers.
- **HL7 FHIR R4 Exchange:** Bidirectional `Patient`, `Location`, and `Encounter` sync with HAPI FHIR R4, atomic `BEGIN IMMEDIATE` queue claiming, automatic retries, and loop prevention.
- **RBAC, FastAPI REST Layer & Audit Trail:** `ADMIN`, `ADMISSION_OFFICER`, `NURSE`, and `DOCTOR` roles enforced across both Streamlit services and FastAPI HTTP endpoints (`401`/`403`/`429`), backed by PBKDF2-HMAC-SHA256 (600,000 iterations) and a SHA-256 hash-chained audit ledger.
- **Multilingual & Accessible UI:** Complete English, Telugu, and Hindi support, audio/voice cues, 360px mobile-responsive layout, and a 5-step replayable onboarding tour.

---

## 4. How the System Works

### Patient Admission & Bed Allocation
1. Staff selects a patient, target department, compatibility/isolation flags, and an available bed.
2. `create_patient_admission()` in `services/admission_service.py` validates inputs, enforces server-side isolation designation (`isolation_required` / `isolation_type`), verifies surge-adjusted capacity, inserts the `Admitted` record in `patient_admissions`, updates `department_resources`, bumps the operational cache version, and queues an outbound FHIR `CREATE` event.
3. `get_bed_board_data()` reads `patient_admissions`, `department_resources`, and `bed_status` so the Bed Board reflects the bed as **Occupied** immediately.

### Patient Discharge
1. Authorized staff (`ADMIN`, `ADMISSION_OFFICER`, or `DOCTOR`; `NURSE` is denied with `AccessDeniedError` / HTTP `403`) discharges an active admission.
2. `discharge_patient()` marks the record `Discharged`, decrements `occupied_capacity` and increments `available_capacity` in `department_resources`, and queues an outbound FHIR `UPDATE` (`finished`) event.

### Surge Mode, Reallocation & Restoration
1. Admin activates Surge Mode (`services/surge_service.py` / `ui/surge_book.py`) with surge type, severity percentage, and affected departments.
2. `surge_current_state` persists capacity holds and playbook actions while `surge_events` logs the audit record.
3. `get_available_beds_for_department()` and `get_bed_board_data()` restrict normal admissions from surge-held beds until Surge Mode is deactivated and baseline capacity is restored.

### Six-Hour Discharge Predictions (Forecast-Only)
- `get_six_hour_discharge_predictions()` combines recent `hospital_census_daily` discharge rates with patient-level elapsed length of stay and clinical note cues to highlight beds likely to free within `<= 6h`.
- **Strict Invariant:** Predicted discharges are planning-only indicators—they **never** release an occupied bed, **never** decrement `occupied_capacity`, and **never** create a real discharge.

### Inbound & Outbound HL7 FHIR Synchronization
- **Inbound:** `sync_incoming_encounters()` polls HAPI FHIR `Encounter` resources, maps `Patient` and `Location` to local IDs and existing hospital beds, runs bed safety checks (available, compatible department, not occupied/maintenance/EVS), and invokes `create_patient_admission(..., origin="FHIR")` or `discharge_patient(..., origin="FHIR")`.
- **Outbound:** `process_fhir_sync_queue()` atomically claims due `PENDING`/`RETRYING` rows via `_claim_due_queue_items()` (`BEGIN IMMEDIATE` → `'PROCESSING'`), creates/updates `Patient`, `Location`, and `Encounter` resources on HAPI FHIR, records mappings in `fhir_resource_mappings`, and updates `patient_admissions.fhir_sync_status` to `'SYNCED'` (preserving `data_source='LOCAL'`).

---

## 5. HL7 FHIR R4 Integration

- **Client & Sync Engine:** `services/fhir_client.py` (using `fhir.resources` + `httpx`/urllib with configurable `FHIR_BASE_URL`, `FHIR_TIMEOUT_SECONDS`, `FHIR_MAX_RETRIES`) and `services/fhir_sync_service.py` (including `start_fhir_sync_worker()` for background retry processing).
- **Resource Mapping:**
  - `Patient` ↔ local `patient_id` & demographics (with HL7 R4 gender normalization)
  - `Location` ↔ existing VitalOptima `bed_number` & `department` (reuses the single local bed inventory)
  - `Encounter` ↔ `patient_admissions.admission_id` (requires inpatient class `IMP`; rejects outpatient `AMB` or invalid bed states)
- **Bed Board Indicators:** Occupied beds display `LOCAL · SYNCED`, `LOCAL · SYNC PENDING`, `LOCAL · SYNC FAILED`, or `FHIR · SYNCED` with Encounter ID and last-synced timestamp.
- **Retries & Loop Prevention:** Transient network/5xx errors retry with exponential backoff up to **3 automatic retries** (`PENDING` → `RETRYING` → `FAILED`), with manual retry in Settings. Inbound FHIR records carry `origin="FHIR"` so they are never re-queued outbound.
- **Demo Scripts:** `scripts/seed_fhir_demo.py` and `scripts/mc3_fhir_demo.py`.

---

## 6. Technology Stack

| Layer | Technologies (Verified from `pyproject.toml` & `requirements.txt`) |
| :--- | :--- |
| **Frontend UI** | Streamlit (`>=1.35.0`), Plotly (`>=5.18.0`), Pillow (`>=10.0.0`) |
| **REST API (RBAC)** | FastAPI, Pydantic (`services/rbac_api.py`) |
| **Optimization** | Google OR-Tools (`>=9.8.0` — SCIP/CBC MILP & CP-SAT), SciPy (`>=1.11.0`) |
| **Machine Learning** | scikit-learn (`>=1.3.0`), Pandas (`>=2.0.0`), NumPy (`>=1.24.0`) |
| **Healthcare Standard** | HL7 FHIR R4 (`fhir.resources>=7.1.0`), `httpx>=0.27.0`, HAPI FHIR |
| **Databases** | SQLite (WAL mode operational DB), PostgreSQL (`psycopg2-binary>=2.9.9`, `sqlalchemy>=2.0.0`) |
| **AI & Voice** | `openai>=1.12.0` / Gemini / Deterministic offline engine, `piper-tts>=1.2.0` |
| **Testing & Quality** | `pytest>=8.0.0`, `pytest-cov>=4.1.0`, `ruff>=0.3.0`, `bandit>=1.7.5`, `mypy>=1.9.0` |
| **Containerization** | Docker & Docker Compose (`Dockerfile`, `docker-compose.yml`) |

---

## 7. Project Architecture

```mermaid
flowchart LR
    UI["Streamlit UI (app.py, ui/views/*, @st.fragment)"] --> Services
    API["FastAPI RBAC API (services/rbac_api.py: 401/403/429)"] --> Services

    subgraph Services ["Application Services (services/)"]
        Adm["admission_service.py & bed_board_service.py"]
        Surge["surge_service.py & resource_service.py"]
        Auth["auth_service.py, auth_session.py & auth_audit.py"]
        AI["dashboard_summarizer.py & alert_manager.py"]
        FhirSync["fhir_sync_service.py & fhir_client.py"]
    end

    subgraph Analytics ["ML & OR-Tools Engines (models/ & src/)"]
        Forecast["forecaster.py & public_forecast_validator.py"]
        Opt["optimizer.py & scenario_optimizer.py (MILP)"]
        Roster["nurse_roster.py (3-Phase CP-SAT)"]
        AIProv["ai_provider.py (Deterministic / Grok / Gemini)"]
    end

    Services --> Analytics
    Services --> DB["Operational DB: SQLite WAL (db/vitaloptima.db) + PostgreSQL Sync (db/postgres.py)"]
    FhirSync <--> HAPI["External HAPI FHIR R4 Server (http://localhost:8080/fhir)"]
```

- **`app.py` & `ui/`:** Streamlit entrypoint, role-aware sidebar/router, custom CSS, Bed Board, Surge Book, onboarding, and domain views.
- **`services/`:** Core business logic—admissions, bed board, surge management, RBAC & FastAPI REST API, FHIR queue/sync, alerts, voice/TTS, and AI summaries.
- **`models/` & `src/`:** Forecasting, conformal validation, MILP/stochastic bed optimization, CP-SAT nurse rostering, and AI provider abstractions.
- **`db/`:** SQLite schema initialization/migrations (`db/database.py`), PostgreSQL mirror (`db/postgres.py`), and NL2SQL helpers (`db/nlp_query.py`).
- **`scripts/`:** Readiness probes, backups, FHIR demo scripts, and NFR benchmark/verification runners.

---

## 8. Database and Data Flow

VitalOptima uses **SQLite (`db/vitaloptima.db`, WAL mode)** as its fast local operational database with optional **PostgreSQL** synchronization (`DATABASE_URL`, `db/postgres.py`, `sync_outbox`).

| Table | Responsibility | Authoritative For |
| :--- | :--- | :--- |
| `patient_admissions` | Active/historical admissions, bed assignments, isolation flags, FHIR sync fields (`data_source`, `fhir_encounter_id`, `fhir_sync_status`) | **Occupied bed status & active patient occupancy** |
| `department_resources` | Total, occupied, available, and unavailable bed counts per unit | **Aggregate department capacity** |
| `bed_status` | Individual bed overrides (`Available`, `Maintenance`, `EVS Cleaning`, `Unavailable`) | **Individual non-occupied bed states** |
| `surge_current_state` & `surge_events` | Active surge mode holds, capacity reductions, playbook actions, and history | **Surge reallocation & restoration** |
| `fhir_sync_queue` & `fhir_resource_mappings` | Outbound/inbound operations, `PROCESSING` claim locks, retry counts, external-to-local ID maps | **FHIR sync state & loop/duplicate prevention** |
| `users`, `user_sessions`, `rate_limit_events`, `audit_logs` | PBKDF2 credentials, `ADMIN`/`ADMISSION_OFFICER`/`NURSE`/`DOCTOR` roles, throttling, and hash-chained audit logs | **Security, RBAC & audit integrity** |

---

## 9. Installation and Setup

### Prerequisites
- **Python 3.11+**
- **Git**
- Optional: **Docker / Docker Compose** (for containerized deployment or local HAPI FHIR R4 server)

### Option A: Local Setup (Python)

1. **Clone the repository:**
   ```bash
   git clone https://github.com/VenkataMadhuSudan/HWA26-RB2W.git
   cd HWA26-RB2W
   ```
2. **Create and activate a virtual environment:**
   ```powershell
   # Windows PowerShell
   python -m venv venv
   .\venv\Scripts\Activate.ps1
   ```
   ```bash
   # Linux / macOS
   python3 -m venv venv
   source venv/bin/activate
   ```
3. **Install dependencies:**
   ```bash
   pip install --upgrade pip
   pip install -r requirements.txt
   ```
4. **Configure environment variables:**
   Copy `.env.example` to `.env` and configure:
   - Local demo mode: `APP_ENV=development`, `SEED_DEMO_USERS=true`
   - Production mode: `APP_ENV=production`, `SEED_DEMO_USERS=false`, `SESSION_SIGNING_KEY=<64-char-hex-secret>`
   - Optional integrations: `DATABASE_URL` (PostgreSQL), `FHIR_BASE_URL=http://localhost:8080/fhir`, `GEMINI_API_KEY`, `ISOLATION_CAPABLE_BEDS`, `NEGATIVE_PRESSURE_BEDS`
5. **Initialize the database & start VitalOptima:**
   ```bash
   python -c "from db.database import init_db; init_db()"
   streamlit run app.py
   ```
   Open `http://localhost:8501` in your browser.
6. **Optional — Start the FastAPI RBAC REST API:**
   ```bash
   python -m uvicorn services.rbac_api:app --host 127.0.0.1 --port 8000
   ```
7. **Optional — One-command Linux/macOS startup script (`start.sh`):**
   ```bash
   ./start.sh --check   # Verify DB readiness and environment
   ./start.sh           # Start VitalOptima
   ```

### Option B: Docker Compose (App + HAPI FHIR R4)

`docker-compose.yml` launches both `vitaloptima-decision-engine` (`http://localhost:8501`) and `vitaloptima-hapi-fhir` (`http://localhost:8080/fhir`):

```bash
docker compose up -d --build
```

To start only HAPI FHIR in Docker alongside a local `streamlit run app.py`:
```bash
docker compose up -d hapi-fhir
```

---

## 10. How to Use VitalOptima

1. **Sign In:** Log in via the login page using an `ADMIN`, `ADMISSION_OFFICER`, `NURSE`, or `DOCTOR` account.
2. **Operations Dashboard:** Monitor live bed/staff KPIs, arrival forecasts, active alerts, optimization summaries, and the embedded **Live Bed Management** board.
3. **Admission Workspace:** Admit patients to compatible available beds (including isolation-capable beds when required), inspect 6-hour discharge readiness predictions, transfer or discharge patients, and trigger **Sync FHIR**.
4. **Resource Management & Surge Book:** Adjust ward capacities and activate/deactivate **Surge Mode** to reallocate beds and follow the operational playbook.
5. **Demand Forecasting & Nurse Rostering:** Review validation metrics, ~90% conformal intervals, and generate a 7-day constraint-checked nurse roster or run staff what-if scenarios.
6. **Optimization & What-If Simulator:** Solve MILP bed allocations or simulate mass-casualty surges.
7. **AI Insights & Historical Records:** Query operational metrics in natural language or inspect historical records safely.
8. **Settings:** Provision users/roles, inspect the SHA-256 audit log, switch languages (English / Telugu / Hindi), replay onboarding, or manage the **HL7 FHIR Exchange & Sync Queue**.

---

## 11. Testing and Performance Verification

### Automated Test Suites & Coverage (`pytest`)
Run the full automated suite with coverage verification (`>= 60%` across `services`, `models`, `db`, `src`):

```powershell
$env:APP_ENV="testing"; python -m pytest tests/ --cov=services --cov=models --cov=db --cov=src --cov-report=term-missing --cov-fail-under=60
```

Targeted domain suites:
```powershell
$env:APP_ENV="testing"; python -m pytest tests/test_r1_surge_and_bed_validation.py tests/test_r2_validation_and_rostering.py tests/test_fhir_integration.py tests/test_r4_auth_rbac.py tests/test_localization.py tests/test_audit_remediations.py -v
```

### Performance Benchmarks & Single NFR Runner
- **Backend Performance Benchmark (`scripts/nfr_benchmark.py`):** Verifies 200-bed MILP optimization completes in `< 10s` and fresh (cache-cleared) backend dashboard data refresh completes in `< 3s`.
  ```bash
  python scripts/nfr_benchmark.py
  ```
- **Extended Multi-View & Concurrency Benchmark (`scripts/benchmark_nfr.py`):** Measures MILP, Stochastic MILP, 7-day CP-SAT nurse rostering, `AppTest` UI render latency, and 8 concurrent simulated user requests.
  ```bash
  python scripts/benchmark_nfr.py
  ```
- **Unified Windows PowerShell Runner (`scripts/run_nfr_checks.ps1`):** Runs `scripts/nfr_benchmark.py` followed by `pytest --cov`.
  ```powershell
  .\scripts\run_nfr_checks.ps1
  ```
- **Lint Check:**
  ```bash
  ruff check .
  ```

### Live HAPI FHIR Demonstration
With HAPI FHIR running at `http://localhost:8080/fhir`:
```bash
python scripts/seed_fhir_demo.py
python scripts/mc3_fhir_demo.py
```

---

## 12. Repository Structure

```text
VitalOptima/
├── app.py                     # Main Streamlit application & role-based router
├── config.py                  # Paths, timezone, FHIR, rate-limit & env config
├── docker-compose.yml         # VitalOptima + HAPI FHIR R4 container setup
├── Dockerfile                 # Multi-stage non-root container build
├── start.sh                   # Startup and readiness verification script
├── requirements.txt           # Python runtime & dev dependencies
├── pyproject.toml             # Project metadata, ruff, bandit & pytest settings
├── .env.example               # Environment configuration template
├── db/                        # SQLite schema/migrations, PostgreSQL sync & NL2SQL
├── models/                    # Forecaster, validator, MILP, stochastic & nurse roster
├── services/                  # Admissions, bed board, surge, RBAC/API, FHIR, alerts, AI
├── ui/                        # Streamlit styles, bed board, surge book & view panels
├── localization/              # English, Telugu & Hindi translation dictionaries
├── data/                      # Baseline hospital datasets & preprocessing scripts
├── scripts/                   # DB readiness, backups, FHIR demos & NFR benchmarks
├── tests/                     # Unit, integration, security, UI & E2E test suites
└── docs/                      # Architecture, audit & methodology documentation
```

---

## 13. Future Scope

- Real-time HL7 FHIR Subscription/webhook push notifications to complement polling-based inbound discovery.
- Automated Playwright browser E2E CI gate and Lighthouse accessibility checks across all views.
- Automated PostgreSQL schema migration tooling for multi-node hospital deployments.

---

## 14. Contributing and License

- **Contributing:** Create a feature branch, keep changes scoped, ensure `ruff check .` and relevant `pytest` suites pass, and open a pull request into `main`.
- **License:** No `LICENSE` file is currently present in this repository. Add a `LICENSE` file at the repository root before public distribution if an open-source license (such as MIT) is intended.
