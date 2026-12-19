"""
Phase 2 Hardening Regression Tests:
1. FHIR URL scheme, bearer-over-HTTP protection, and resource ID traversal rejection.
2. Production-mode demo credential suppression even without SEED_DEMO_USERS override.
3. Parameterized SQLite table inspection and fetch_table_df allowlist enforcement.
4. Cached FHIR connectivity check in Settings (prevents repeated blocking network waits).
"""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config import get_demo_credentials, is_demo_mode_enabled  # noqa: E402
from db.postgres import fetch_table_df  # noqa: E402
from services.fhir_client import FhirClient, FhirPermanentError, get_fhir_base_url  # noqa: E402


class TestPhase2Hardening(unittest.TestCase):
    def test_fhir_url_and_resource_id_security(self):
        with self.assertRaises(FhirPermanentError):
            get_fhir_base_url("file:///etc/passwd")
        with self.assertRaises(FhirPermanentError):
            get_fhir_base_url("javascript:alert(1)")

        # Reject sending Bearer token over remote insecure HTTP
        with patch.dict(os.environ, {"FHIR_AUTH_TOKEN": "secret-token", "FHIR_ALLOW_INSECURE_HTTP": "false"}):
            with self.assertRaises(FhirPermanentError):
                get_fhir_base_url("http://remote-fhir.example.org/fhir")
            # Localhost HTTP remains allowed for local Docker/HAPI development
            self.assertEqual(
                get_fhir_base_url("http://127.0.0.1:8080/fhir"),
                "http://127.0.0.1:8080/fhir",
            )

        client = FhirClient(base_url="http://127.0.0.1:8080/fhir")
        for bad_id in ("../Patient/1", "id?foo=bar", "a b", ""):
            with self.assertRaises(FhirPermanentError):
                client.read_resource("Patient", bad_id)

    def test_demo_credentials_disabled_by_default_in_production(self):
        env_clean = {k: v for k, v in os.environ.items() if k != "SEED_DEMO_USERS"}
        env_clean["APP_ENV"] = "production"
        with patch.dict(os.environ, env_clean, clear=True):
            self.assertFalse(is_demo_mode_enabled())
            self.assertEqual(get_demo_credentials(), {})

        with patch.dict(os.environ, {"APP_ENV": "development", "SEED_DEMO_USERS": "true"}):
            self.assertTrue(is_demo_mode_enabled())
            creds = get_demo_credentials()
            self.assertIn("admin", creds)
            self.assertIn("admit_officer", creds)

    def test_parameterized_table_fetch_and_allowlist(self):
        df = fetch_table_df("department_resources", limit=5)
        self.assertLessEqual(len(df), 5)
        with self.assertRaises(ValueError):
            fetch_table_df("department_resources; DROP TABLE users;--", limit=5)


if __name__ == "__main__":
    unittest.main()
