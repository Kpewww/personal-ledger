from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

NO_STORE = {"Cache-Control": "private, no-store"}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def error_response(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"code": code, "message": message}, status_code=status, headers=NO_STORE)


def install(app):
    @app.exception_handler(ApiError)
    async def _api(_: Request, exc: ApiError):
        return error_response(exc.status, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, exc: RequestValidationError):
        return error_response(400, "BAD_REQUEST", "请求参数不完整或格式有误。")

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException):
        if exc.status_code == 404:
            return error_response(404, "NOT_FOUND", "接口路径不存在。")
        if exc.status_code == 405:
            return error_response(404, "NOT_FOUND", "该路径不支持此方法。")
        return error_response(400, "BAD_REQUEST", str(exc.detail))


MAX_BODY = 65536


async def read_limited(request: Request, limit: int = MAX_BODY) -> bytes:
    """按流读取请求体并在超限时立即停止（Content-Length 缺失的分块请求也受限）。"""
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > limit):
        raise ApiError(400, "BAD_REQUEST", "请求体过大。")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise ApiError(400, "BAD_REQUEST", "请求体过大。")
        chunks.append(chunk)
    return b"".join(chunks)
