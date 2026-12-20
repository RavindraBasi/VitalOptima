"""
VitalOptima FastAPI RBAC REST API Layer.

Exposes HTTP endpoints over VitalOptima's existing service and RBAC layer,
mapping authentication, authorization, and rate-limit exceptions to standard
HTTP status codes (401 Unauthorized, 403 Forbidden, 429 Too Many Requests).
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from services.admission_service import (
    create_patient_admission,
    discharge_patient,
    get_active_admissions,
    get_operational_admission_summary,
)
from services.auth_service import (
    AccessDeniedError,
    AuthenticationRequiredError,
    RateLimitExceededError,
    authenticate_user,
    create_new_user,
    get_all_users,
    get_recent_audit_logs,
    require_permission,
    validate_server_session,
)
from services.bed_board_service import get_bed_board_data
from services.resource_service import get_recent_forecasts_snapshot

app = FastAPI(
    title="VitalOptima RBAC API",
    version="2.0.0",
    description="Role-based REST API for VitalOptima (ADMIN, DOCTOR, NURSE, ADMISSION_OFFICER, HOSPITAL_OPERATIONS_MANAGER).",
)


@app.exception_handler(AuthenticationRequiredError)
async def _handle_auth_required(_request: Request, exc: AuthenticationRequiredError) -> JSONResponse:
    return JSONResponse(status_code=401, content={"detail": str(exc)})


@app.exception_handler(AccessDeniedError)
async def _handle_access_denied(_request: Request, exc: AccessDeniedError) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": str(exc)})


@app.exception_handler(RateLimitExceededError)
async def _handle_rate_limit(_request: Request, exc: RateLimitExceededError) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={"detail": str(exc), "retry_after_seconds": exc.retry_after_seconds},
        headers={"Retry-After": str(exc.retry_after_seconds)},
    )


def _get_authenticated_actor(
    authorization: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise AuthenticationRequiredError("Missing or invalid Bearer authorization token.")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise AuthenticationRequiredError("Empty Bearer authorization token.")
    user = validate_server_session(token)
    if not user:
        raise AuthenticationRequiredError("Invalid or expired session token.")
    return user


class LoginRequest(BaseModel):
    username: str
    password: str


class AdmissionRequest(BaseModel):
    patient_id: str
    patient_name: str
    department: str
    admission_type: str = "Emergency"
    age: Optional[int] = None
    gender: Optional[str] = None
    bed_number: Optional[str] = None
    clinical_notes: str = ""


class DischargeRequest(BaseModel):
    discharge_notes: str = ""


class CreateUserRequest(BaseModel):
    username: str
    password: str
    role: str
    full_name: str
    department: str = "Hospital Operations"


@app.post("/api/auth/login")
def api_login(body: LoginRequest, request: Request) -> Dict[str, Any]:
    client_ip = request.client.host if request.client else None
    user = authenticate_user(body.username, body.password, ip_address=client_ip)
    if not user:
        raise AuthenticationRequiredError("Invalid credentials or account locked.")
    return {
        "username": user["username"],
        "role": user["role"],
        "full_name": user.get("full_name"),
        "session_token": user["session_token"],
    }


@app.get("/api/beds")
def api_get_beds(user: Dict[str, Any] = Depends(_get_authenticated_actor)) -> Dict[str, Any]:
    beds = get_bed_board_data(actor_user=user)
    return {"count": len(beds), "beds": beds}


@app.get("/api/admissions")
def api_get_admissions(
    department: Optional[str] = None,
    limit: int = 100,
    user: Dict[str, Any] = Depends(_get_authenticated_actor),
) -> Dict[str, Any]:
    rows = get_active_admissions(department_filter=department, limit=limit, actor_user=user)
    return {"count": len(rows), "admissions": rows}


@app.get("/api/admissions/summary")
def api_get_admissions_summary(
    user: Dict[str, Any] = Depends(_get_authenticated_actor),
) -> Dict[str, Any]:
    return get_operational_admission_summary(actor_user=user)


@app.post("/api/admissions", status_code=201)
def api_create_admission(
    body: AdmissionRequest,
    user: Dict[str, Any] = Depends(_get_authenticated_actor),
) -> Dict[str, Any]:
    return create_patient_admission(
        patient_id=body.patient_id,
        patient_name=body.patient_name,
        department=body.department,
        admission_type=body.admission_type,
        age=body.age,
        gender=body.gender,
        bed_number=body.bed_number,
        clinical_notes=body.clinical_notes,
        actor_user=user,
    )


@app.post("/api/admissions/{admission_id}/discharge")
def api_discharge_patient(
    admission_id: str,
    body: DischargeRequest,
    user: Dict[str, Any] = Depends(_get_authenticated_actor),
) -> Dict[str, Any]:
    return discharge_patient(
        admission_id=admission_id,
        discharge_notes=body.discharge_notes,
        actor_user=user,
    )


@app.get("/api/forecasts")
def api_get_forecasts(user: Dict[str, Any] = Depends(_get_authenticated_actor)) -> Dict[str, Any]:
    require_permission("forecasting.view", user)
    return get_recent_forecasts_snapshot()


@app.get("/api/audit-logs")
def api_get_audit_logs(
    limit: int = 20,
    user: Dict[str, Any] = Depends(_get_authenticated_actor),
) -> Dict[str, Any]:
    logs = get_recent_audit_logs(limit=limit, actor_user=user)
    return {"count": len(logs), "logs": logs}


@app.get("/api/admin/users")
def api_list_users(user: Dict[str, Any] = Depends(_get_authenticated_actor)) -> Dict[str, Any]:
    users = get_all_users(actor_user=user)
    return {"count": len(users), "users": users}


@app.post("/api/admin/users", status_code=201)
def api_create_user(
    body: CreateUserRequest,
    user: Dict[str, Any] = Depends(_get_authenticated_actor),
) -> Dict[str, Any]:
    created = create_new_user(
        username=body.username,
        password=body.password,
        role=body.role,
        full_name=body.full_name,
        department=body.department,
        actor_user=user,
    )
    return {"created": True, "user": created}
