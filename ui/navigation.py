ADMISSION_REGISTER_PAGE = "admission_register"
ADMISSION_ROSTER_PAGE = "admission_roster"
ADMISSION_MATRIX_PAGE = "admission_matrix"
ADMISSION_SETTINGS_PAGE = "admission_settings"
LEGACY_ADMISSION_WORKSPACE_PAGE = "Admission Workspace"

DOCTOR_DASHBOARD_PAGE = "Doctor Dashboard"
NURSE_DASHBOARD_PAGE = "Nurse Dashboard"
OPS_DASHBOARD_PAGE = "Operations Dashboard"
OPS_WHATIF_PAGE = "Staffing & What-If"
ROLE_SETTINGS_PAGE = "User Preferences"

ADMISSION_SECTION_BY_PAGE = {
    ADMISSION_REGISTER_PAGE: "register",
    ADMISSION_ROSTER_PAGE: "roster",
    ADMISSION_MATRIX_PAGE: "matrix",
    ADMISSION_SETTINGS_PAGE: "settings",
}


def get_default_page_for_role(role: str | None) -> str:
    """Return the authoritative landing workspace page for each RBAC role."""
    norm = str(role or "").strip().upper()
    if norm == "ADMISSION_OFFICER":
        return ADMISSION_REGISTER_PAGE
    if norm == "DOCTOR":
        return DOCTOR_DASHBOARD_PAGE
    if norm == "NURSE":
        return NURSE_DASHBOARD_PAGE
    if norm == "HOSPITAL_OPERATIONS_MANAGER":
        return OPS_DASHBOARD_PAGE
    return "Dashboard"
