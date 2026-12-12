from fastapi import HTTPException


def error_payload(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}


class APIError(HTTPException):
    def __init__(self, status: int, code: str, message: str, *, headers=None):
        super().__init__(status_code=status, detail={"code": code, "message": message}, headers=headers)


def missing_resource() -> APIError:
    return APIError(404, "not_found", "Resource not found.")


def conflict(message: str) -> APIError:
    return APIError(409, "conflict", message)


def unavailable() -> APIError:
    return APIError(503, "service_unavailable", "A required service is unavailable. Retry later.")


def unauthorized() -> APIError:
    return APIError(
        401, "invalid_credentials", "A valid agent bearer token is required.",
        headers={"WWW-Authenticate": "Bearer"},
    )
