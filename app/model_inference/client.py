"""کلاینت async با صف محدود، مهلت سراسری و اتصال‌های قابل استفادهٔ مجدد."""

import asyncio
from collections.abc import AsyncGenerator
import json
import math
from contextlib import asynccontextmanager

import httpx
from pydantic import ValidationError

from app.model_inference.contract import AnalyzeRequest, AnalyzeResponse, VerifyEvidenceRequest, VerifyEvidenceResponse


class InferenceError(Exception):
    def __init__(self, code: str, status_code: int = 503):
        super().__init__(code)
        self.code = code
        self.status_code = status_code
        self.metrics = {}

    @property
    def retryable(self) -> bool:
        """فقط خطاهای موقتی شبکه و ظرفیت اجازهٔ تلاش مجدد دارند."""
        return self.status_code in (429, 503, 504)


SAFE_GATEWAY_ERRORS = frozenset(
    {
        "overloaded",
        "model_not_ready",
        "context_limit_exceeded",
        "incomplete_generation",
        "invalid_engine_response",
        "engine_response_too_large",
        "engine_deadline_exceeded",
        "engine_unavailable",
        "client_disconnected",
    }
)

SAFE_TIMINGS = (
    "engine_prompt_tokens",
    "prompt_tokenization_ms",
    "engine_request_ms",
    "engine_prompt_ms",
    "engine_predicted_ms",
    "response_validation_ms",
)


@asynccontextmanager
async def _response_bytes(response: httpx.Response):
    stream = response.aiter_bytes()
    try:
        yield stream
    finally:
        if isinstance(stream, AsyncGenerator):
            await stream.aclose()


async def _gateway_error(response: httpx.Response) -> InferenceError:
    """فقط کدهای ثابت قرارداد منتقل می‌شوند؛ بدنهٔ خطا ممکن است دادهٔ حساس داشته باشد."""
    body = bytearray()
    async with _response_bytes(response) as stream:
        async for chunk in stream:
            if len(body) + len(chunk) > 4096:
                break
            body.extend(chunk)
    try:
        detail = json.loads(body).get("detail")
    except (ValueError, AttributeError):
        detail = None
    code = detail if isinstance(detail, str) and detail in SAFE_GATEWAY_ERRORS else "inference_http_error"
    error = InferenceError(code, response.status_code)
    for key in ("input_tokens", "context_limit", "output_limit"):
        value = response.headers.get("X-ATS-" + key.replace("_", "-"), "")
        if value.isascii() and value.isdigit() and len(value) <= 9:
            error.metrics[key] = int(value)
    return error


class Capacity:
    def __init__(self, active: int, waiting: int):
        if active < 1 or waiting < 0:
            raise ValueError("ظرفیت نامعتبر است")
        self.limit = active + waiting
        self.pending = 0
        self.semaphore = asyncio.Semaphore(active)

    @asynccontextmanager
    async def slot(self):
        # بدون await بین بررسی و افزایش؛ در یک event loop اتمیک است.
        if self.pending >= self.limit:
            raise InferenceError("overloaded", 429)
        self.pending += 1
        try:
            async with self.semaphore:
                yield
        finally:
            self.pending -= 1


class InferenceClient:
    def __init__(self, url, token_factory, *, timeout=60.0, active=2, waiting=4, transport=None):
        if not url or timeout <= 0:
            raise ValueError("نشانی سرویس و مهلت باید تنظیم شوند")
        self.timeout = timeout
        self.token_factory = token_factory
        self.capacity = Capacity(active, waiting)
        self.http = httpx.AsyncClient(
            base_url=url.rstrip("/"),
            timeout=httpx.Timeout(timeout, connect=min(timeout, 5.0)),
            limits=httpx.Limits(max_connections=active, max_keepalive_connections=active),
            transport=transport,
            trust_env=False,
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.http.aclose()

    async def analyze(self, request: AnalyzeRequest) -> AnalyzeResponse:
        return await self._post("/v1/analyze", request, AnalyzeResponse)

    async def verify_evidence(self, request: VerifyEvidenceRequest) -> VerifyEvidenceResponse | None:
        try:
            return await self._post("/v1/verify-evidence", request, VerifyEvidenceResponse)
        except InferenceError as error:
            if error.status_code == 404:
                # نسخهٔ قبلی درگاه در فاصلهٔ انتشار Worker و درگاه قابل استفاده می‌ماند.
                return None
            raise

    async def _post(self, endpoint, request, response_model):
        try:
            # زمان صف، امضا، ارسال و اعتبارسنجی همگی داخل مهلت قرار دارند.
            async with asyncio.timeout(self.timeout), self.capacity.slot():
                token = self.token_factory()
                async with self.http.stream(
                    "POST", endpoint, json=request.model_dump(), headers={"X-Internal-Auth": token}
                ) as response:
                    if response.status_code != 200:
                        raise await _gateway_error(response)
                    body = bytearray()
                    async with _response_bytes(response) as stream:
                        async for chunk in stream:
                            body.extend(chunk)
                            if len(body) > 65536:
                                raise InferenceError("response_too_large", 502)
                result = response_model.model_validate_json(bytes(body))
                for key in SAFE_TIMINGS:
                    try:
                        value = float(response.headers.get("X-ATS-Time-" + key.replace("_", "-"), ""))
                    except ValueError:
                        continue
                    if (
                        math.isfinite(value)
                        and 0 <= value < 1e9
                        and (key != "engine_prompt_tokens" or value.is_integer())
                    ):
                        result._timings_ms[key] = value
                return result
        except (TimeoutError, httpx.TimeoutException):
            raise InferenceError("deadline_exceeded", 504) from None
        except httpx.HTTPError:
            raise InferenceError("inference_unavailable", 503) from None
        except ValidationError:
            raise InferenceError("invalid_inference_response", 502) from None
