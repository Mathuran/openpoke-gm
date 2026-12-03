"""HTTP routes for the mock Gmail backend (mounted only when OPENPOKE_GMAIL_BACKEND=mock)."""

from __future__ import annotations

import html

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from . import get_mock_gmail

router = APIRouter(prefix="/mock-gmail", tags=["mock-gmail"])

_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Mock Gmail</title>
<style>body{{font-family:system-ui,sans-serif;max-width:32rem;margin:4rem auto;padding:0 1rem;color:#1f2937}}
h1{{font-size:1.25rem}}code{{background:#f3f4f6;padding:.1rem .3rem;border-radius:4px}}</style></head>
<body><h1>{title}</h1><p>{body}</p></body></html>"""


@router.get("/oauth/consent", response_class=HTMLResponse)
async def mock_gmail_consent(connection_id: str) -> HTMLResponse:
    """Stands in for Google's OAuth consent screen: activates the pending connection."""

    mock = get_mock_gmail()
    try:
        connection = mock.activate(connection_id)
    except KeyError:
        page = _PAGE.format(title="Unknown connection", body=f"No pending connection <code>{html.escape(connection_id)}</code>.")
        return HTMLResponse(page, status_code=404)
    body = (
        f"Mock Gmail connected as <code>{html.escape(connection.mailbox_email)}</code>. "
        "Close this tab and press “Refresh status” in OpenPoke."
    )
    return HTMLResponse(_PAGE.format(title="Mock Gmail connected", body=body))


__all__ = ["router"]
