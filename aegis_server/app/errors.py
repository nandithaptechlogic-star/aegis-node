import logging
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

log = logging.getLogger("aegis.errors")

# Core error code constants
ENROLL_KEY_INVALID = "ENROLL_KEY_INVALID"
AGENT_AUTH_INVALID = "AGENT_AUTH_INVALID"
SERVER_UNREACHABLE = "SERVER_UNREACHABLE"
TELEMETRY_SCHEMA_INVALID = "TELEMETRY_SCHEMA_INVALID"
SENSOR_UNAVAILABLE = "SENSOR_UNAVAILABLE"
DB_LOCKED_OR_DOWN = "DB_LOCKED_OR_DOWN"
MODEL_RETRAIN_SKIPPED = "MODEL_RETRAIN_SKIPPED"
WS_TICKET_EXPIRED = "WS_TICKET_EXPIRED"

AUTH_INVALID_CREDENTIALS = "AUTH_INVALID_CREDENTIALS"
AUTH_RATE_LIMITED = "AUTH_RATE_LIMITED"
AUTH_TOKEN_INVALID = "AUTH_TOKEN_INVALID"
AUTH_REFRESH_REUSE = "AUTH_REFRESH_REUSE"
OWNERSHIP_DENIED = "OWNERSHIP_DENIED"
NODE_NOT_FOUND = "NODE_NOT_FOUND"
WEBHOOK_SSRF_BLOCKED = "WEBHOOK_SSRF_BLOCKED"
REQUEST_VALIDATION_FAILED = "REQUEST_VALIDATION_FAILED"
INTERNAL_SERVER_ERROR = "INTERNAL_SERVER_ERROR"


class AegisError(Exception):
    """Structured domain error carrying error_code, component, message, and actionable hint."""

    def __init__(
        self,
        error_code: str,
        component: str,
        message: str,
        hint: str,
        status_code: int = 400,
        detail: str | None = None,
    ):
        super().__init__(message)
        self.error_code = error_code
        self.component = component
        self.message = message
        self.hint = hint
        self.status_code = status_code
        self.detail = detail

    def to_dict(self) -> dict:
        payload = {
            "error_code": self.error_code,
            "component": self.component,
            "message": self.message,
            "hint": self.hint,
            "detail": self.message,  # Backward compatibility with FastAPI clients reading .detail
        }
        if self.detail is not None:
            payload["field_detail"] = self.detail
        return payload


def register_exception_handlers(app: FastAPI):
    @app.exception_handler(AegisError)
    async def _aegis_error_handler(request: Request, exc: AegisError):
        log.warning(
            "[%s] %s: %s",
            exc.error_code,
            exc.component,
            exc.message,
            extra={
                "error_code": exc.error_code,
                "component": exc.component,
                "http_status": exc.status_code,
                "client_ip": request.client.host if request.client else None,
            },
        )
        return JSONResponse(status_code=exc.status_code, content=exc.to_dict())

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(request: Request, exc: RequestValidationError):
        errs = exc.errors()
        first = errs[0] if errs else {}
        loc = ".".join(str(p) for p in first.get("loc", [])) or "body"
        msg_part = first.get("msg", "Invalid payload")
        is_telemetry = "/telemetry" in request.url.path
        code = TELEMETRY_SCHEMA_INVALID if is_telemetry else REQUEST_VALIDATION_FAILED
        comp = "aegis_server.ingest" if is_telemetry else "aegis_server.api"
        message = f"Validation failed on '{loc}': {msg_part}."
        hint = "Ensure telemetry payload matches Record/BatchIn schema (rid, ts_us, metrics dict)." if is_telemetry else "Check request body fields and types against the API schema."

        log.warning(
            "[%s] %s: %s",
            code,
            comp,
            message,
            extra={
                "error_code": code,
                "component": comp,
                "http_status": 422,
                "client_ip": request.client.host if request.client else None,
            },
        )
        return JSONResponse(
            status_code=422,
            content={
                "error_code": code,
                "component": comp,
                "message": message,
                "hint": hint,
                "detail": message,
                "errors": [{"loc": ".".join(str(p) for p in e.get("loc", [])), "msg": e.get("msg"), "type": e.get("type")} for e in errs],
            },
        )

    @app.exception_handler(SQLAlchemyError)
    async def _db_error_handler(request: Request, exc: SQLAlchemyError):
        log.error(
            "[%s] aegis_server.db: Database operation failed: %s",
            DB_LOCKED_OR_DOWN,
            exc.__class__.__name__,
            exc_info=True,
            extra={"error_code": DB_LOCKED_OR_DOWN, "component": "aegis_server.db", "http_status": 503},
        )
        err = AegisError(
            error_code=DB_LOCKED_OR_DOWN,
            component="aegis_server.db",
            message="Database is temporarily locked or unreachable.",
            hint="Verify AEGIS_DATABASE_URL, PostgreSQL availability, or SQLite busy_timeout.",
            status_code=503,
        )
        return JSONResponse(status_code=503, content=err.to_dict())

    @app.exception_handler(Exception)
    async def _unhandled_error_handler(request: Request, exc: Exception):
        log.error(
            "[%s] aegis_server.api: Unhandled exception on %s: %s",
            INTERNAL_SERVER_ERROR,
            request.url.path,
            exc,
            exc_info=True,
            extra={"error_code": INTERNAL_SERVER_ERROR, "component": "aegis_server.api", "http_status": 500},
        )
        err = AegisError(
            error_code=INTERNAL_SERVER_ERROR,
            component="aegis_server.api",
            message="An unexpected server error occurred.",
            hint="Inspect server logs for the full stack trace and request context.",
            status_code=500,
        )
        return JSONResponse(status_code=500, content=err.to_dict())
