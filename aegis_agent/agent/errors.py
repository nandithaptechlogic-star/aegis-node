"""Structured error taxonomy and formatting helpers for AegisNode Edge Agent."""
from dataclasses import dataclass

ENROLL_KEY_INVALID = "ENROLL_KEY_INVALID"
AGENT_AUTH_INVALID = "AGENT_AUTH_INVALID"
SERVER_UNREACHABLE = "SERVER_UNREACHABLE"
TELEMETRY_SCHEMA_INVALID = "TELEMETRY_SCHEMA_INVALID"
SENSOR_UNAVAILABLE = "SENSOR_UNAVAILABLE"
DB_LOCKED_OR_DOWN = "DB_LOCKED_OR_DOWN"
SERVER_INTERNAL_ERROR = "SERVER_INTERNAL_ERROR"


@dataclass
class AgentError(Exception):
    error_code: str
    component: str
    message: str
    hint: str

    def __str__(self) -> str:
        return f"[{self.error_code}] {self.component}: {self.message} | Hint: {self.hint}"

    def to_dict(self) -> dict:
        return {
            "error_code": self.error_code,
            "component": self.component,
            "message": self.message,
            "hint": self.hint,
        }


def parse_server_error(resp, default_code: str, default_component: str, default_hint: str) -> AgentError:
    """Parse structured server JSON error payload or map HTTP status cleanly."""
    try:
        data = resp.json()
    except Exception:
        data = {}

    if isinstance(data, dict) and data.get("error_code"):
        return AgentError(
            error_code=str(data["error_code"]),
            component=str(data.get("component") or default_component),
            message=str(data.get("message") or data.get("detail") or f"HTTP {resp.status_code}"),
            hint=str(data.get("hint") or default_hint),
        )

    code = default_code
    hint = default_hint
    if resp.status_code == 401:
        code = ENROLL_KEY_INVALID if "register" in getattr(resp, "url", "") else AGENT_AUTH_INVALID
    elif resp.status_code == 422:
        code = TELEMETRY_SCHEMA_INVALID
        hint = "Inspect the rejected payload fields and collector sensor output."
    elif resp.status_code == 503:
        code = DB_LOCKED_OR_DOWN
        hint = "Central server database is temporarily locked or unreachable."
    elif resp.status_code >= 500:
        code = SERVER_INTERNAL_ERROR
        hint = "Check central server logs for unhandled exceptions."

    msg = str(data.get("detail") or resp.text[:200] or f"HTTP {resp.status_code}") if isinstance(data, dict) else f"HTTP {resp.status_code}"
    return AgentError(error_code=code, component=default_component, message=msg, hint=hint)
