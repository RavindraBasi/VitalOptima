# VitalOptima – Hospital Command Center

**VitalOptima** is an AI-assisted hospital operations intelligence and resource optimization platform. It helps hospital administrators, bed managers, admission officers, doctors, and nurses track real-time bed occupancy, manage patient admissions and discharges, coordinate mass-casualty surge capacity, forecast incoming demand, optimize bed and nurse schedules, and exchange admission data using **HL7 FHIR R4**.

> [!IMPORTANT]
> **Clinical Decision Support Boundary:** VitalOptima is an administrative and operational decision-support system. It does **not** perform autonomous medical diagnosis or treatment. Operational recommendations and discharge predictions require review by authorized hospital staff before clinical action is taken.

---

## Table of Contents

1. [Why VitalOptima?](#1-why-vitaloptima)
2. [Key Features](#2-key-features)
3. [How the System Works](#3-how-the-system-works)
4. [HL7 FHIR Integration](#4-hl7-fhir-integration)
5. [Technology Stack](#5-technology-stack)
6. [Project Architecture](#6-project-architecture)
7. [Database and Data Flow](#7-database-and-data-flow)
8. [Installation and Setup](#8-installation-and-setup)
9. [How to Use VitalOptima](#9-how-to-use-vitaloptima)
10. [Testing and Performance Verification](#10-testing-and-performance-verification)
11. [Repository Structure](#11-repository-structure)
12. [Future Scope](#12-future-scope)
13. [Contributing and License](#13-contributing-and-license)

---

## 1. Why VitalOptima?

Hospitals routinely face rapidly changing patient arrivals, uneven ward occupancy, nursing shortages, and unexpected emergencies. When bed availability is tracked manually or across disconnected spreadsheets, teams face:

- **Delayed bed assignments** and Emergency Department (ED) overcrowding.
- **Double-booking risks** when multiple staff assign the same bed simultaneously.
- **Slow surge response** during mass-casualty or seasonal spikes.
- **Disconnected external systems** when hospital admission feeds are not synchronized in a healthcare standard.

VitalOptima brings live bed tracking, mathematical optimization, demand forecasting, surge playbooks, and HL7 FHIR interoperability into one unified command center.

---

## 2. Key Features

- **Hospital Operations Dashboard:** Real-time KPIs for general beds, ICU beds, operating suites, and clinical staffing, paired with arrival forecast charts, optimization comparisons, and active alerts.
- **Patient Admission & Discharge Management:** Transactional inpatient admission, ward transfer, and discharge workflows with duplicate-request idempotency and bed-level collision protection.
- **Individual Bed Board & Status Tracking:** Visual grid showing every hospital bed (`Available`, `Occupied`, `Maintenance`, `EVS Cleaning`, `Unavailable` / surge-held), patient details, 6-hour freeing indicators, and FHIR sync badges.
- **Department Capacity Management:** Tracks total, occupied, available, and unavailable bed counts across hospital departments (`Medicine`, `Surgery`, `Medical ICU`, `Surgical ICU`, `CICU`, `Pediatrics`, `Obstetrics`, `Orthopedics`, `ED Adult`, `ED Pediatric`, `ED Resuscitation`, `Observation`, `Step-Down`, `Intermediate Care`, `Telemetry`, `Day Surgery`).
- **Surge Mode & Surge Book:** Activates emergency surge protocols (e.g., Mass Casualty, Outbreak), dynamically reserves/reallocates departmental capacity, records a structured Surge Book playbook, and restores baseline capacity when deactivated.
- **Six-Hour Discharge Predictions:** Estimates how many and which occupied beds are likely to become free in the next 6 hours based on recent census discharge history and admission context—strictly labeled as **forecast-only**.
- **Forecasting & Resource Optimization:**
  - **Demand Forecasting:** Ridge Regression and Random Forest time-series models with ~90% split conformal prediction intervals.
  - **Bed & Resource Optimizer:** Google OR-Tools MILP (`SCIP` / `CBC`) and two-stage stochastic optimization respecting clinical compatibility and nurse-to-patient ratios.
  - **7-Day Nurse Rostering:** Google OR-Tools CP-SAT shift scheduler enforcing staffing ratios, rest rules, and leave constraints, plus a staff what-if simulator.
- **AI-Powered Dashboard Summaries:** Natural-language operational Q&A and executive insights (`services/dashboard_summarizer.py`) with deterministic offline fallback (`DeterministicProvider`) when no external LLM API key is configured.
- **HL7 FHIR R4 Integration:** Bidirectional `Patient`, `Location`, and `Encounter` synchronization with a HAPI FHIR R4 server, automatic retries, and dashboard data-source badges.
- **Authentication, RBAC & Audit Trail:** PBKDF2-HMAC-SHA256 password hashing, brute-force lockout, rate limiting, role-based access (`ADMIN`, `ADMISSION_OFFICER`, `NURSE`, `DOCTOR`), FastAPI REST RBAC endpoints (`401`/`403`/`429`), and a SHA-256 hash-chained audit log.
- **Multilingual & Accessible UI:** Full English, Telugu, and Hindi translations (`localization/translations.py`), audio/voice alert cues, mobile-friendly 360px layout, and a replayable 5-step onboarding tour.

---

## 3. How the System Works

### Patient Admission & Bed Allocation
1. Staff selects a patient, department, and compatible bed (with optional optimizer/isolation recommendations via `ISOLATION_CAPABLE_BEDS` and `NEGATIVE_PRESSURE_BEDS`).
2. `services/admission_service.py` validates inputs, checks surge-adjusted capacity and bed availability, inserts the `Admitted` row in `patient_admissions`, updates `department_resources`, and queues an outbound FHIR `CREATE` event.
3. `services/bed_board_service.py` reads the authoritative `patient_admissions` and `department_resources` tables so the Bed Board immediately reflects the bed as **Occupied**.

### Patient Discharge
1. Authorized staff triggers discharge on an active admission.
2. `discharge_patient()` marks the admission `Discharged`, decrements `occupied_capacity` and increments `available_capacity` in `department_resources`, and queues an outbound FHIR `UPDATE` (`finished`) event.
3. The Bed Board immediately releases the bed back to **Available**.

### Surge Mode, Reallocation & Restoration
1. An administrator activates Surge Mode in `services/surge_service.py` (`ui/surge_book.py`) by selecting a surge type, severity percentage, and affected departments.
2. `surge_current_state` stores active capacity reductions and playbook actions, and `surge_events` logs the event.
3. `get_available_beds_for_department()` and `get_bed_board_data()` enforce surge-adjusted capacity—holding reserved beds out of routine admissions and marking them on the Bed Board.
4. Deactivating Surge Mode clears the active surge hold and restores normal bed availability.

### Six-Hour Discharge Predictions (Forecast-Only)
- `get_six_hour_discharge_predictions()` inspects recent `hospital_census_daily` discharge averages and active admissions to highlight beds expected to free within `<= 6h`.
- **Important:** Predicted discharges are **planning indicators only**. They never decrement occupancy, never mark a bed as `Available`, and never trigger a real discharge.

### Inbound & Outbound HL7 FHIR Synchronization
- **Inbound:** VitalOptima polls HAPI FHIR for `Encounter` resources (`in-progress`, `arrived`, `triaged`, `onleave`, or `finished`), resolves `Patient` and `Location` references to local IDs and existing hospital beds, checks bed safety (available, compatible department, not occupied/maintenance/EVS), and creates or discharges admissions via `admission_service.py` (never writing directly to capacity tables).
- **Outbound:** Local admissions and discharges are queued in `fhir_sync_queue`. When processed, VitalOptima creates/updates the corresponding `Patient`, `Location`, and `Encounter` resources in HAPI FHIR, stores mappings in `fhir_resource_mappings`, and updates the admission's status to `SYNCED`.

---

## 4. HL7 FHIR Integration

VitalOptima uses **HL7 FHIR R4** (`fhir.resources` + `services/fhir_client.py` + `services/fhir_sync_service.py`) to exchange admission data with an external **HAPI FHIR** server while keeping VitalOptima's local database as the operational source of truth for hospital bed inventory.

- **Mapped Resources:**
  - `Patient` ↔ local `patient_id` & demographics
  - `Location` ↔ existing VitalOptima `bed_number` & `department` (no separate FHIR bed inventory is created)
  - `Encounter` ↔ `patient_admissions.admission_id` (validates inpatient class `IMP` and active/finished status; rejects outpatient `AMB` or invalid bed states)
- **Sync Visibility & Data Source Badges:** Each occupied bed on the Bed Board displays its origin and sync state:
  - `LOCAL · SYNCED` / `LOCAL · SYNC PENDING` / `LOCAL · SYNC FAILED` (created in VitalOptima)
  - `FHIR · SYNCED` (imported from HAPI FHIR)
- **Retries & Loop Prevention:** Recoverable network/5xx errors retry with exponential backoff up to **3 automatic retries** (`PENDING` → `RETRYING` → `FAILED`), with manual retry in Settings. Inbound events carry `origin="FHIR"` so they are never re-queued outbound in a loop.
- **Demo Scripts:** Use `scripts/seed_fhir_demo.py` and `scripts/mc3_fhir_demo.py` against a running HAPI FHIR server (`http://localhost:8080/fhir`).

---

## 5. Technology Stack

| Layer | Technologies |
| :--- | :--- |
| **Frontend UI** | Streamlit (`>=1.35.0`), Plotly (`>=5.18.0`), Pillow |
| **REST API (RBAC)** | FastAPI, Pydantic |
| **Optimization** | Google OR-Tools (`>=9.8.0` — SCIP/CBC MILP & CP-SAT), SciPy |
| **Machine Learning** | scikit-learn (`>=1.3.0`), Pandas (`>=2.0.0`), NumPy (`>=1.24.0`) |
| **Healthcare Standard** | HL7 FHIR R4 (`fhir.resources>=7.1.0`), `httpx>=0.27.0`, HAPI FHIR |
| **Databases** | SQLite (local operational DB), PostgreSQL (`psycopg2-binary`, `sqlalchemy>=2.0.0`) |
| **Voice / Audio** | `piper-tts` / Web Speech / optional `faster-whisper` |
| **Testing & Quality** | `pytest>=8.0.0`, `pytest-cov>=4.1.0`, `ruff>=0.3.0`, `bandit`, `mypy` |
| **Containerization** | Docker & Docker Compose |

---

## 6. Project Architecture

```mermaid
flowchart LR
    UI["Streamlit UI (app.py, ui/views/*)"] --> Services
    API["FastAPI RBAC API (services/rbac_api.py)"] --> Services

    subgraph Services ["Application Services (services/)"]
        Adm["admission_service.py & bed_board_service.py"]
        Surge["surge_service.py & resource_service.py"]
        Auth["auth_service.py, auth_session.py & auth_audit.py"]
        AI["dashboard_summarizer.py & alert_manager.py"]
        FhirSync["fhir_sync_service.py & fhir_client.py"]
    end

    subgraph Analytics ["Analytics & Optimization (models/)"]
        Forecast["forecaster.py (Ridge / RF + Conformal)"]
        Opt["optimizer.py & scenario_optimizer.py (OR-Tools MILP)"]
        Roster["nurse_roster.py (OR-Tools CP-SAT)"]
    end

    Services --> Analytics
    Services --> DB["Operational DB: SQLite (db/vitaloptima.db) + PostgreSQL Sync (db/postgres.py)"]
    FhirSync <--> HAPI["External HAPI FHIR R4 Server (http://localhost:8080/fhir)"]
```

- **`app.py` & `ui/`:** Streamlit entrypoint, navigation router, custom styling, Bed Board, Surge Book, onboarding, and domain views.
- **`services/`:** Core business logic—admissions, bed board, surge management, RBAC/audit, FHIR sync queue, alerts, and AI summaries.
- **`models/`:** Forecasting, MILP bed optimization, stochastic scenario optimization, and 7-day nurse rostering.
- **`db/`:** SQLite schema initialization/migrations (`db/database.py`), PostgreSQL mirror (`db/postgres.py`), and NL2SQL helpers (`db/nlp_query.py`).
- **`scripts/`:** Readiness checks, backups, FHIR demo seeders, and NFR benchmark/test runners.

---

## 7. Database and Data Flow

VitalOptima uses **SQLite (`db/vitaloptima.db`)** for fast transactional operations with optional **PostgreSQL** synchronization (`DATABASE_URL`, `db/postgres.py`, and `sync_outbox`).

| Table | Responsibility | Authoritative For |
| :--- | :--- | :--- |
| `patient_admissions` | Active and historical admissions, bed assignments, FHIR sync fields (`data_source`, `fhir_encounter_id`, `fhir_sync_status`) | **Occupied bed status & active patient occupancy** |
| `department_resources` | Total, occupied, available, and unavailable bed counts per department | **Aggregate department capacity** |
| `bed_status` | Individual bed overrides (`Available`, `Maintenance`, `EVS Cleaning`, `Unavailable`) | **Individual non-occupied bed states** |
| `surge_current_state` & `surge_events` | Active surge mode state, capacity reductions, playbook, and surge history | **Surge capacity holds & restoration** |
| `fhir_sync_queue` & `fhir_resource_mappings` | Outbound/inbound FHIR operations, retry counts, and external-to-local ID maps | **FHIR sync state & loop/duplicate prevention** |
| `users`, `user_sessions`, `rate_limit_events`, `audit_logs` | Authentication, RBAC roles, throttling, and hash-chained audit trail | **Security, access control & audit integrity** |

---

## 8. Installation and Setup

### Prerequisites
- **Python 3.11+**
- **Git**
- Optional: **Docker / Docker Compose** (only needed if running the containerized app or local HAPI FHIR server)

### Option A: Local Setup (Python)

1. **Clone the repository and enter the folder:**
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
   Copy `.env.example` to `.env` and adjust values as needed:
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

### Option B: Docker Compose (App + HAPI FHIR R4)

`docker-compose.yml` starts both `vitaloptima-decision-engine` (`http://localhost:8501`) and `vitaloptima-hapi-fhir` (`http://localhost:8080/fhir`):

```bash
docker compose up -d --build
```

To run only HAPI FHIR locally alongside a bare-metal `streamlit run app.py`:
```bash
docker compose up -d hapi-fhir
```

---

## 9. How to Use VitalOptima

1. **Sign In:** Log in via the login screen (e.g., `ADMIN`, `ADMISSION_OFFICER`, `NURSE`, or `DOCTOR` accounts provisioned by Admin).
2. **Command Center Dashboard:** Review live bed/staff KPIs, arrival forecasts, active alerts, Before-vs-After optimization metrics, and the embedded **Live Bed Management** board.
3. **Admission Workspace (Admission Officer / Clinical Staff):** Admit patients to compatible available beds, review 6-hour discharge predictions, transfer or discharge patients, and trigger **Sync FHIR**.
4. **Resource Management & Surge Book:** Update ward capacities and activate/deactivate **Surge Mode** to reallocate beds and review the operational playbook.
5. **Demand Forecasting & Nurse Rostering:** Inspect forecast validation metrics, ~90% conformal intervals, and generate a 7-day constraint-checked nurse roster or test staff what-if scenarios.
6. **Optimization & What-If Simulator:** Run MILP bed allocation or stress-test hospital capacity under surge scenarios.
7. **AI Insights & Historical Records:** Ask operational questions in natural language or query historical records safely.
8. **Settings:** Manage users/roles, review the SHA-256 audit log, switch languages (English / Telugu / Hindi), replay onboarding, or inspect and retry the **HL7 FHIR Exchange & Sync Queue**.

---

## 10. Testing and Performance Verification

### Automated Test Suites & Coverage (`pytest`)
Run the full automated suite with coverage verification (`>= 60%` across `services`, `models`, `db`, `src`):

```powershell
$env:APP_ENV="testing"; python -m pytest tests/ --cov=services --cov=models --cov=db --cov=src --cov-report=term-missing --cov-fail-under=60
```

Targeted domain suites:
```powershell
$env:APP_ENV="testing"; python -m pytest tests/test_r1_surge_and_bed_validation.py tests/test_r2_validation_and_rostering.py tests/test_fhir_integration.py tests/test_r4_auth_rbac.py tests/test_localization.py -v
```

### Performance Benchmark & Single NFR Runner
- **Performance Benchmark (`scripts/nfr_benchmark.py`):** Verifies 200-bed MILP optimization completes in `< 10s` and fresh (cache-cleared) backend dashboard data refresh completes in `< 3s`.
  ```bash
  python scripts/nfr_benchmark.py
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

## 11. Repository Structure

```text
VitalOptima/
├── app.py                     # Main Streamlit application & role-based router
├── config.py                  # Paths, timezone, FHIR, rate-limit & env config
├── docker-compose.yml         # VitalOptima + HAPI FHIR R4 container setup
├── Dockerfile                 # Multi-stage non-root container build
├── requirements.txt           # Python runtime & dev dependencies
├── pyproject.toml             # Project metadata, ruff, bandit & pytest settings
├── .env.example               # Environment configuration template
├── db/                        # SQLite schema/migrations, PostgreSQL sync & NL2SQL
├── models/                    # Forecaster, MILP, stochastic optimizer & nurse roster
├── services/                  # Admissions, bed board, surge, RBAC/API, FHIR, alerts, AI
├── ui/                        # Streamlit styles, bed board, surge book & view panels
├── localization/              # English, Telugu & Hindi translation dictionaries
├── data/                      # Baseline hospital datasets & preprocessing scripts
├── scripts/                   # DB readiness, backups, FHIR demos & NFR benchmarks
├── tests/                     # Unit, integration, security, UI & E2E test suites
└── docs/                      # Architecture, audit & methodology documentation
```

---

## 12. Future Scope

- Real-time HL7 FHIR Subscription/webhook push notifications instead of polling-based inbound discovery.
- Automated Playwright browser E2E CI gate and Lighthouse accessibility checks across all views.
- Expanded external multi-hospital dataset benchmarks and automated PostgreSQL schema migration tooling.

---

## 13. Contributing and License

- **Contributing:** Create a feature branch, keep changes scoped, ensure `ruff check .` and relevant `pytest` suites pass, and open a pull request into `main`.
- **License:** No `LICENSE` file is currently present in this repository. Add a `LICENSE` file at the repository root before public distribution if an open-source license (such as MIT) is intended.
