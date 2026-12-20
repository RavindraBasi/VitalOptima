# VitalOptima R4 + R2 Evaluation Demonstration Guide

> **Non-Production Environment Only:** The demo credentials below apply **only** when `APP_ENV=development` (or `demo`) and `SEED_DEMO_USERS=true`. Production mode (`APP_ENV=production`) disables demo seeding and hides all quick-login buttons and credential hints.

---

## Application Startup Commands

### Primary Streamlit Application
```powershell
Set-Location "c:\Users\basir\Desktop\Team BOTS\HWA26-RB2W"
.\.venv\Scripts\python.exe -m streamlit run app.py
```

### Optional RBAC REST API Server (HTTP 401 / 403 / 429)
```powershell
Set-Location "c:\Users\basir\Desktop\Team BOTS\HWA26-RB2W"
.\.venv\Scripts\python.exe -m uvicorn services.rbac_api:app --host 127.0.0.1 --port 8000
```

---

## Non-Production Demo Credentials

| Role | Username | Password | Landing Workspace |
| :--- | :--- | :--- | :--- |
| **ADMIN** | `admin` | `Admin@Vital2026!` | Hospital Command Center Dashboard |
| **ADMISSION_OFFICER** | `admit_officer` | `Admit@Vital2026!` | Admission Control Center |
| **DOCTOR** | `doctor` | `Doctor@Vital2026!` | Doctor Clinical Operations Workspace |
| **NURSE** | `nurse` | `Nurse@Vital2026!` | Nurse Duty Roster & Ward Workspace |
| **HOSPITAL_OPERATIONS_MANAGER** | `ops_manager` | `OpsMgr@Vital2026!` | Operations Analytics & Staffing What-If |

---

## Step-by-Step Evaluator Demonstrations

### DEMO 1: Administrator — User Management & Audit Trail
1. Click **↓** on the login page, then click **Admin (Command Center)** (or sign in as `admin` / `Admin@Vital2026!`).
2. On **Dashboard**, expand **🛡️ Multi-Role Governance & Security Summary (Admin)** to view registered users, active counts, role distribution, and denied event counts.
3. Click **⚙️** (bottom-left of sidebar) to open **Settings & Access Management**:
   - **Tab 1 (`User Directory`)**: Filter by all 5 roles (`ADMIN`, `ADMISSION_OFFICER`, `DOCTOR`, `NURSE`, `HOSPITAL_OPERATIONS_MANAGER`), edit user profile/role, activate/deactivate accounts, or rotate passwords.
   - **Tab 2 (`Provision Accessor`)**: Create a new user account with PBKDF2-HMAC-SHA256 hashing and inspect the 5-role RBAC permission matrix.
   - **Tab 3 (`Security & Audit Trail`)**: Filter events by **User**, **Action**, **Date (`YYYY-MM-DD`)**, or **Outcome**, and click **Verify Audit Log Integrity** to run cryptographic SHA-256 hash-chain verification.

### DEMO 2: Doctor — Scoped Clinical Dashboard & Restricted Access
1. Sign in as **🩺 Doctor** (`doctor` / `Doctor@Vital2026!`).
2. Observe the sidebar shows only clinical modules (`Doctor Dashboard`, `Demand Forecasting`, `Inventory Forecasting`, and bottom `⚙️ User Preferences`).
3. On **Doctor Dashboard**, observe active admissions show **masked patient IDs** (`***-XXX`) and cross-unit clinical notes marked `[Restricted to Attending Unit]`.
4. Confirm User Management (`Settings`) and Security Audit Trail are absent and blocked if accessed directly.

### DEMO 3: Nurse — Personal 7-Day Duty Roster & Confidential Ward View
1. Sign in as **👩‍⚕️ Nurse** (`nurse` / `Nurse@Vital2026!`).
2. Observe the sidebar restricts navigation solely to **👩‍⚕️ Nurse Duty Dashboard** and **⚙️ User Preferences**.
3. On **My 7-Day Duty Roster**, view the nurse's assigned schedule, working hours, night shifts, OFF days, and department shift coverage (with no approve/edit buttons).
4. On **Ward Bed Availability & Assigned Patient Status**, verify patient names are masked to initials (`A. Mehra`), IDs are masked (`***-XXX`), and clinical notes show `[Protected — Nursing Care Scope]`.

### DEMO 4: Admission Officer & Resulting Audit Entry
1. Sign in as **Admission Officer** (`admit_officer` / `Admit@Vital2026!`).
2. Register a new patient admission in **Register New Patient** (e.g., `PAT-DEMO01`, `Medicine`, available bed).
3. Switch to `admin` and open **Settings ⚙️ -> Security & Audit Trail** -> search or filter by `admit_officer` and action `admissions.create` to verify the persisted, hash-chained audit record.

### DEMO 5: Operations Manager — Hospital Analytics & What-If Staffing
1. Sign in as **📊 Ops Manager** (`ops_manager` / `OpsMgr@Vital2026!`).
2. Observe **Operations Analytics** shows aggregated departmental admission counts (`privacy_mode = aggregated_only`) without patient PII.
3. Open **👩‍⚕️ Roster & What-If Sim** in the sidebar and move the **What-If Total Staff Adjustment** slider (e.g. `-15` nurses) to run the live OR-Tools CP-SAT optimizer and inspect updated coverage %, shortfall slots, and feasibility status.

### DEMO 6: Rate Limiting & FastAPI HTTP 401 / 403 / 429
1. **HTTP 401 / 403 / 429 verification** via Python `TestClient` (or live `uvicorn` server):
```powershell
Set-Location "c:\Users\basir\Desktop\Team BOTS\HWA26-RB2W"
.\.venv\Scripts\python.exe -c "
from fastapi.testclient import TestClient
from services.rbac_api import app
from services.auth_service import clear_rate_limit_events, check_and_consume_rate_limit

c = TestClient(app)
print('Unauthenticated /api/admissions -> HTTP', c.get('/api/admissions').status_code)
tok = c.post('/api/auth/login', json={'username':'ops_manager','password':'OpsMgr@Vital2026!'}).json()['session_token']
hdr = {'Authorization': f'Bearer {tok}'}
print('OpsMgr /api/admissions (PII) -> HTTP', c.get('/api/admissions', headers=hdr).status_code)
print('OpsMgr /api/admissions/summary -> HTTP', c.get('/api/admissions/summary', headers=hdr).status_code)
print('OpsMgr /api/audit-logs -> HTTP', c.get('/api/audit-logs', headers=hdr).status_code)
doc_tok = c.post('/api/auth/login', json={'username':'doctor','password':'Doctor@Vital2026!'}).json()['session_token']
clear_rate_limit_events('admission_ops', 'doctor')
for _ in range(30):
    check_and_consume_rate_limit('admission_ops', 'doctor', actor_role='DOCTOR')
r429 = c.post('/api/admissions', json={'patient_id':'PAT-999','patient_name':'Test','department':'Medicine'}, headers={'Authorization': f'Bearer {doc_tok}'})
print('Rate-limited /api/admissions -> HTTP', r429.status_code, 'Retry-After:', r429.headers.get('Retry-After'))
clear_rate_limit_events('admission_ops', 'doctor')
"
```
2. **Streamlit Login Lockout**: Submitting 5 wrong passwords on the login form triggers the `15-minute` persistent lockout banner and records failed login attempts in `audit_logs`.

### DEMO 7: R2 Forecast Validation & Downloadable Report
1. As `admin`, `doctor`, or `ops_manager`, open **Demand Forecasting**.
2. On **Tab 1 (`Operational Demand Forecast`)**, view the 90% Split Conformal Prediction Interval cards, 7-day daily arrivals table (`[Lower, Upper]`), and Model-Wise Calibration Summary.
3. On **Tab 2 (`R2 Public Dataset Validation & 90% PI Report`)**, verify the NHS ED Reattendances HPDM097 validation metrics (`Ridge MAPE 10.07% <= 15%`), switch between `Static Split Conformal` (`86.5%` coverage) and `Adaptive Conformal Inference (ACI)` (`90.4%` coverage), inspect the Test-Set Point Forecasts & Intervals table, and click **⬇️ Report (JSON)** or **⬇️ Report (MD)**.

### DEMO 8: R2 Seven-Day Nurse Roster, Leave & Approval
1. As `admin`, open **Optimization -> 7-Day Nurse Roster Optimization (OR-Tools CP-SAT)**.
2. Optionally expand **🗓️ Individual Nurse Leave / Unavailability**, enter `SR-ICU-001` with Days 1–2 selected, and confirm `LEAVE` appears with **0 Hard Labor Violations**.
3. Click **✅ Approve & Publish 7-Day Roster** to persist the schedule in `approved_nurse_rosters` and log `roster.approve` to the Security & Audit Trail.
