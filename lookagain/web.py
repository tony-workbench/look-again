"""The console: the live run, the scoreboard, before/after trace, approvals, repairs, 3D bike, run brief
and audit queries. The supplier and the manager in the demo are simulated and labelled so.

  python -m lookagain.web        # http://127.0.0.1:8700

This file wires the parts together: web_guard.py (who may ask for what), web_live.py (the live run),
web_inbox.py (questions, answers, Stop) and web_runs.py (recorded runs). With LA_WEB_HOST=0.0.0.0 a
phone on the same network can open the inbox, with a link shown on the live run page. The two keys in
those links are made new at each start and are never printed or logged. On a network you do not trust,
set LA_WEB_CERT and LA_WEB_CERT_KEY (a certificate and its key) so the keys and answers travel over HTTPS.
"""

from __future__ import annotations

import secrets
import socket

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import config, schemas, settings, web_inbox, web_live, web_runs
from .log import log
from .schemas import Health, InboxLinks
from .web_guard import Gate, gate
from .web_state import keep_refusal

HOST = settings.text("LA_WEB_HOST")
HERE_ONLY = HOST in ("127.0.0.1", "localhost")
CERT, CERT_KEY = settings.find("LA_WEB_CERT"), settings.find("LA_WEB_CERT_KEY")
SCHEME = "https" if CERT else "http"
INBOX_KEYS = {"manager": secrets.token_urlsafe(18), "director": secrets.token_urlsafe(18)}
STATIC = config.ROOT / "web" / "static"
DEMO = config.ROOT / "demo"


def lan_ip() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:  # no packet is sent; this finds the network address
        try:
            u.connect(("10.255.255.255", 1))
            return u.getsockname()[0]
        except OSError:
            return "127.0.0.1"


GATE = Gate(
    keys=INBOX_KEYS,
    names={"127.0.0.1", "localhost", "[::1]"} | (set() if HERE_ONLY else {lan_ip()}),
    local={"127.0.0.1", "::1", "localhost"},
    refused=keep_refusal,
)
app = FastAPI(title="Look Again", docs_url=None, redoc_url=None, openapi_url=None)
schemas.add_error_handlers(app, "console")
app.middleware("http")(gate(GATE))
for part in (web_live.router, web_inbox.router, web_runs.router):
    app.include_router(part)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
if DEMO.is_dir():  # the recorded e-bike demo, built by scripts/build_demo.py
    app.mount("/demo", StaticFiles(directory=DEMO, html=True), name="demo")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/inbox")
def inbox_page() -> FileResponse:
    """The manager's inbox, made for a phone: the open questions, one button per answer, and Stop."""
    return FileResponse(STATIC / "inbox.html")


@app.get("/health")
def health() -> Health:
    return schemas.health("console")


@app.get("/api/inbox/link")
def inbox_link(request: Request) -> InboxLinks:
    """The addresses a phone on the same network opens (only when the console listens beyond this computer)."""
    if HERE_ONLY:
        why = "start the console with LA_WEB_HOST=0.0.0.0 to answer from a phone on the same network"
        return InboxLinks(link=None, why=why)
    page = f"{SCHEME}://{lan_ip()}:{config.WEB_PORT}/inbox?k="
    return InboxLinks(link=page + INBOX_KEYS["manager"], director_link=page + INBOX_KEYS["director"])


def main() -> None:
    import uvicorn

    log("console_started", host=HOST, port=config.WEB_PORT)
    print(f"console: {SCHEME}://127.0.0.1:{config.WEB_PORT}", flush=True)
    if not HERE_ONLY:
        print("phone inbox: open the live run page on this computer for the links", flush=True)
    uvicorn.run(
        app,
        host=HOST,
        port=config.WEB_PORT,
        log_level="warning",
        access_log=False,
        ssl_certfile=CERT,
        ssl_keyfile=CERT_KEY,
    )


if __name__ == "__main__":
    main()
