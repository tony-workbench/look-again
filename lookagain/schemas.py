"""The shape of every HTTP request and answer of the console (web.py), the simulated supplier
(distributor.py) and the fal converter (fal_openai.py). An unknown or missing field is refused with
422, so a sender learns of a typing mistake instead of it being ignored.

Errors have one shape everywhere: {"detail": a plain sentence, "code": a fixed name for programs}.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from .bom import BY_LINE
from .log import error_code, log
from .version import code_version


class Strict(BaseModel):
    """No unknown fields, no text where a number belongs, no NaN or infinity."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


# --- errors and health -----------------------------------------------------------------------


class ErrorOut(Strict):
    detail: str
    code: str


class Health(Strict):
    ok: bool
    service: str
    commit: str | None


class ApiError(HTTPException):
    """An HTTP error with the fixed code a program can test for."""

    def __init__(self, status: int, code: str, detail: str, headers: dict[str, str] | None = None) -> None:
        super().__init__(status, detail, headers)
        self.code = code


STATUS_CODES = {
    400: "BAD_REQUEST",
    401: "INBOX_KEY",
    403: "NOT_ALLOWED",
    404: "NOT_FOUND",
    405: "WRONG_METHOD",
    409: "CONFLICT",
    413: "TOO_LARGE",
    422: "BAD_FIELD",
    429: "TOO_MANY_REQUESTS",
    503: "SERVICE_OFFLINE",
}


def health(service: str) -> Health:
    commit = code_version()["commit"]
    return Health(ok=True, service=service, commit=commit if isinstance(commit, str) else None)


def field_errors(exc: RequestValidationError) -> str:
    """Which fields are wrong and why, without repeating what was sent."""
    out = []
    for e in exc.errors()[:5]:
        where = ".".join(str(x) for x in e["loc"] if x not in ("body", "query", "path"))
        out.append(f"{where or 'body'}: {e['msg']}")
    return "; ".join(out)


Handler = Callable[[Request, Exception], Awaitable[Response]]


def add_error_handlers(app: FastAPI, service: str) -> None:
    """The same error body from every route. An error nobody expected is logged by its type and
    answered with one fixed sentence, never with its text."""

    async def known(request: Request, exc: Exception) -> Response:
        if not isinstance(exc, StarletteHTTPException):
            raise exc
        code = exc.code if isinstance(exc, ApiError) else STATUS_CODES.get(exc.status_code, "ERROR")
        body = {"detail": str(exc.detail), "code": code}
        return JSONResponse(body, status_code=exc.status_code, headers=exc.headers)

    async def bad_field(request: Request, exc: Exception) -> Response:
        if not isinstance(exc, RequestValidationError):
            raise exc
        return JSONResponse({"detail": field_errors(exc), "code": "BAD_FIELD"}, status_code=422)

    async def unexpected(request: Request, exc: Exception) -> Response:
        log("unexpected_error", "error", app=service, route=request.url.path, code=error_code(exc))
        return JSONResponse({"detail": "internal server error", "code": "INTERNAL"}, status_code=500)

    handlers: list[tuple[type[Exception], Handler]] = [
        (StarletteHTTPException, known),
        (RequestValidationError, bad_field),
        (Exception, unexpected),
    ]
    for kind, handler in handlers:
        app.add_exception_handler(kind, handler)


# --- the simulated supplier --------------------------------------------------------------------


def _known_line(line: int) -> int:
    if line not in BY_LINE:
        raise ValueError("no such line in the parts list")
    return line


Line = Annotated[int, AfterValidator(_known_line)]
Dist = Literal["dk", "alt"]
Name = Annotated[str, Field(min_length=1, max_length=200)]
Pieces = Annotated[int, Field(ge=1, le=10_000_000)]
Price = Annotated[float, Field(ge=0)]


class WorldCfg(Strict):
    """What the simulated supplier does wrong in this world, on purpose."""

    hang: dict[str, int] | None = None  # "order:150": 2 -> that call hangs past the client's timeout, twice
    lose: dict[str, int] | None = None  # the same, and the request never lands
    down_until: float | None = None  # every call gets 503 until this time
    processing_lines: list[int] | None = None
    late_acks: list[int] | None = None
    dup_acks: list[int] | None = None
    unlined_acks: list[int] | None = None  # acknowledgements that name the part, not the line
    note_price_acks: list[int] | None = None  # the price is only in the note
    ack_up: dict[str, float] | None = None  # line: percent confirmed above the ordered price
    slips: dict[str, float] | None = None  # line: weeks its delivery slips
    tracking: dict[str, float] | None = None


class WorldIn(Strict):
    world: Name
    cfg: WorldCfg = WorldCfg()


class OfferSet(Strict):
    unit_price: Price | None = None
    stock: Annotated[int, Field(ge=0)] | None = None
    lead_weeks: Annotated[int, Field(ge=0)] | None = None
    packaging: str | None = None
    moq: Pieces | None = None
    description: str | None = None
    status: str | None = None


class OfferChange(Strict):
    dist: Dist = "dk"
    mpn: Name
    set: OfferSet


class ChangeIn(Strict):
    world: Name
    changes: list[OfferChange] = []
    cfg: WorldCfg = WorldCfg()


class OrderIn(Strict):
    """An order from the buyer. The two conditions are checked in the same step that takes the stock."""

    po: Name
    line: Line
    customer_ref: Name
    mpn: Name
    qty: Pieces
    unit_price: Price
    dist: Dist = "dk"
    max_unit_price: Price | None = None
    backorder_ok: bool | None = None


class OrderOut(Strict):
    order_id: int  # -1: still being processed, no need to send it again
    status: Literal["accepted", "processing"]
    ship_now: int
    backorder: int
    lead_weeks: int
    charged_unit_price: float


class ExpediteIn(Strict):
    fee_per_unit: Price


class ExpediteOut(Strict):
    order_id: int
    charged_usd: float
    pieces: int
    eta_week: float


class PublishOut(Strict):
    published: int
    of: int
    topic: str | None = None
    why: str | None = None


class WorldOut(Strict):
    world: str
    products: int


class Ok(Strict):
    ok: bool = True


# --- the console ---------------------------------------------------------------------------------

Mode = Literal["scratch", "plain", "reapprove", "look_again"]


class LiveIn(Strict):
    """Start one live run. The same operation_id twice returns the same run instead of a second one."""

    mode: Mode = "look_again"
    manager_delay: Annotated[float, Field(ge=0, le=600)] = 2.0
    break_at_123: bool = False
    phone: bool = False
    operation_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{8,80}$")] | None = None


class LiveOut(Strict):
    run: str
    operation_id: str | None = None


class PlugIn(Strict):
    when: Literal["next_send", "now"] = "next_send"
    run: str | None = None


class PlugOut(Strict):
    armed: bool


class AnswerIn(Strict):
    """One of the card's options, or yes or no to a signature. `revision` and `shown_at` are the ones the
    inbox was sent: an answer to a question that has changed since is refused."""

    option: Annotated[str, Field(min_length=1, max_length=80)] | None = None
    approve: bool | None = None
    revision: Annotated[str, Field(max_length=64)] | None = None
    shown_at: Annotated[str, Field(max_length=40)] | None = None


class StopIn(Strict):
    source: Annotated[str, Field(min_length=1, max_length=80)] = "Stop button"
    reason: Annotated[str, Field(min_length=1, max_length=200)] = "a person pressed Stop"


class StopState(Strict):
    source: str
    reason: str | None = None
    at: float | None = None
    run: str | None = None


class ResumeOut(Strict):
    resumed: bool


class CardOption(Strict):
    id: str
    text: str
    extra_usd: float | None = None


class Approved(Strict):
    supplier: str | None = None
    unit_price: float | None = None
    qty: int | None = None


class Placed(Strict):
    """An order for this line that is already in, from an earlier answer."""

    supplier: str
    qty: int
    confirmed: bool  # false: sent, and nobody answered whether the supplier has it


class NowOffer(Strict):
    supplier: str | None = None
    unit_price: float | None = None
    stock: int | None = None
    lead_weeks: float | None = None


class MinimumOrder(Strict):
    """A line ordered in more pieces than the build needs, because of the supplier's minimum order."""

    line: int
    need: int
    qty: int
    extra_usd: float


class OrderAt(Strict):
    supplier: str
    qty: int
    unit_price: float


class MovedLine(Strict):
    """A line that changed since the whole order was approved: as approved, and as it would be ordered now."""

    line: int
    part: str | None = None
    approved: OrderAt
    now: list[OrderAt]  # two when the line was split between the suppliers, none when it is left out
    why: list[str] = []  # what else changed: stock, packaging, minimum order, the part's status


class InboxAsk(Strict):
    """One open question as the phone inbox draws it."""

    id: str
    kind: Literal["line", "unknown", "late", "sign"]
    event: str
    revision: str  # changes when the card, the people it is for or the question itself changes
    asked_at: str | None = None
    answer_by: str | None = None  # when it goes to the deputy or runs out, UTC
    shown_at: str  # when this console first sent it to an inbox, UTC
    can_answer: bool  # whether the key this page was opened with may answer it
    for_: str = Field(serialization_alias="for", validation_alias="for")
    escalated: bool = False
    line: int | None = None
    part: str | None = None
    title: str | None = None
    note: str | None = None
    options: list[CardOption] = []
    approved: Approved | None = None
    now: NowOffer | None = None
    placed: list[Placed] | None = None
    rule: list[str] | None = None
    order: dict[str, object] | None = None
    delivery: dict[str, object] | None = None
    total: float | None = None
    package: str | None = None
    package_summary: dict[str, object] | None = None
    minimum_orders: list[MinimumOrder] | None = None
    moved: list[MovedLine] | None = None  # on a signature on the whole order again
    unchanged: int | None = None  # how many other lines it has; null when the list is the order as first approved
    choice: str | None = None
    extra_usd: float | None = None


class InboxOut(Strict):
    run: str | None
    revision: int  # grows whenever anything below changes
    role: str | None  # manager or director by the key; null on the console's own computer
    stopped: StopState | None
    asks: list[InboxAsk]


class PackageLine(Strict):
    """One line of the order a signature is about."""

    line: int
    part: str | None
    supplier: str
    qty: int  # the pieces to order
    need: int  # the pieces the build needs; fewer than qty when the supplier's minimum order is larger
    unit_price: float


class PackageLines(Strict):
    lines: list[PackageLine]


class InboxLinks(Strict):
    """Phone addresses, one per role. Shown on the live run page only, never printed."""

    link: str | None  # the manager's
    director_link: str | None = None
    why: str | None = None


# --- the converter -------------------------------------------------------------------------------


class ChatMessage(BaseModel):
    """OpenAI's message; fields this converter does not use are ignored, as OpenAI's clients send many."""

    role: Literal["system", "developer", "user", "assistant", "tool"]
    content: str | list[dict[str, object]] | None = None


class ChatIn(BaseModel):
    model: str | None = None
    messages: Annotated[list[ChatMessage], Field(min_length=1, max_length=200)]
    max_tokens: Annotated[int, Field(ge=1)] | None = None
    max_completion_tokens: Annotated[int, Field(ge=1)] | None = None
    stream: bool = False
