# Trial of #327: a comment only, to try the deploy of a branch to dev. Not to be merged.
"""The MCP route of the entry (#200): JSON-RPC over streamable HTTP, one tool, ``send_links``.

The digest task of the Claude app calls the tool through a personal custom
connector. Every answer is one JSON object (no stream, no session). The
functions here are pure: ``main.py`` gives them the parsed body, the maximum
number of items, the check of one link and the function that sends one, and
takes back the body and the status. The token is checked before, by ``main.py``.
Nothing here logs a URL, a brief or the token.
"""

import base64
import logging
from pathlib import Path

LATEST = "2025-06-18"
# 2025-11-25 is accepted so that a client asking for it gets the icon in the shape it knows. It is not
# the fallback: that version also asks that a bad tool argument is a tool error, not a protocol error.
VERSIONS = ("2025-11-25", LATEST, "2025-03-26", "2024-11-05")
INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32600, -32601, -32602

# The cover at 128 px (a copy of assets/cover-art/linkcast-cover-128.png: the entry is deployed from this
# folder only), read once. Clients that render icons must support PNG; the data URI keeps it behind the token.
ICON_FILE = Path(__file__).with_name("icon.png")
ICONS = [
    {
        "src": "data:image/png;base64," + base64.b64encode(ICON_FILE.read_bytes()).decode("ascii"),
        "mimeType": "image/png",
        "sizes": ["128x128"],
    }
]

TOOL = {
    "name": "send_links",
    "description": (
        "Send links of articles to LinkCast, which turns each one into a podcast episode. "
        "Call it once with every link of the digest."
    ),
    "inputSchema": {
        "type": "object",
        "required": ["items"],
        "properties": {
            "items": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "required": ["url"],
                    "properties": {
                        "url": {"type": "string", "description": "http or https address of the article"},
                        "brief": {
                            "type": "string",
                            "description": "optional one-line summary, in the episode notes, not spoken",
                        },
                    },
                },
            }
        },
    },
}


def failure(request_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def success(request_id, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def send_items(items: list, max_items: int, check, send) -> tuple[list[str], dict]:
    """Process the items in order; return one line per item and the count of each outcome.

    ``check(url, brief)`` returns the reason a link is refused, or None.
    ``send(url, brief)`` returns ``(outcome, detail)``: ``started`` with the execution id,
    ``duplicate``, ``limit_reached``, ``error`` or ``unavailable`` (the counter could not be read).
    After the first ``limit_reached`` or ``unavailable`` the rest of the valid items get the
    same outcome without another call to ``send``.
    """
    lines, counts, stop = [], dict.fromkeys(("started", "duplicate", "rejected", "limit_reached", "error", "unavailable"), 0), None
    for number, item in enumerate(items, start=1):
        reason = None
        if number > max_items:
            reason = f"over the maximum of {max_items} items per call"
        elif not isinstance(item, dict):
            reason = "the item is not an object"
        else:
            reason = check(item.get("url"), item.get("brief", ""))
        if reason:
            counts["rejected"] += 1
            lines.append(f"{number} rejected: {reason}")
            continue
        outcome, detail = (stop, "") if stop else send(item["url"], item.get("brief", ""))
        if outcome in ("limit_reached", "unavailable"):
            stop = outcome
        counts[outcome] += 1
        if outcome == "unavailable":
            lines.append(f"{number} error: could not check the daily limit, retry")
        else:
            lines.append(f"{number} {outcome}" + (f" {detail}" if detail else ""))
    return lines, counts


def call_tool(arguments, max_items: int, check, send) -> dict:
    items = arguments.get("items")
    lines, counts = send_items(items, max_items, check, send)
    logging.info(
        "mcp send_links: items=%d started=%d duplicate=%d rejected=%d limit=%d error=%d",
        len(items),
        counts["started"],
        counts["duplicate"],
        counts["rejected"],
        counts["limit_reached"],
        counts["error"] + counts["unavailable"],
    )
    lines.append(f"started {counts['started']} of {len(items)}")
    # The whole call failed only when the counter could not be read and nothing else was decided.
    failed = bool(counts["unavailable"]) and not (counts["started"] or counts["duplicate"] or counts["limit_reached"])
    return {"content": [{"type": "text", "text": "\n".join(lines)}], "isError": failed}


def handle(body, max_items: int, check, send) -> tuple[dict | str, int]:
    """Answer one JSON-RPC request: the body of the answer and the HTTP status."""
    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or not isinstance(body.get("method"), str):
        return failure(None, INVALID_REQUEST, "not a JSON-RPC request"), 400
    if "id" not in body:
        return "", 202  # a notification: no answer
    request_id, method, params = body["id"], body["method"], body.get("params")
    params = params if isinstance(params, dict) else {}
    if method == "initialize":
        asked = params.get("protocolVersion")
        return success(
            request_id,
            {
                "protocolVersion": asked if asked in VERSIONS else LATEST,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "linkcast", "version": "1", "icons": ICONS},
            },
        ), 200
    if method == "ping":
        return success(request_id, {}), 200
    if method == "tools/list":
        return success(request_id, {"tools": [TOOL]}), 200
    if method == "tools/call":
        arguments = params.get("arguments")
        items = arguments.get("items") if isinstance(arguments, dict) else None
        if params.get("name") != TOOL["name"] or not isinstance(items, list) or not items:
            return failure(request_id, INVALID_PARAMS, "send_links needs a non-empty list: items"), 200
        return success(request_id, call_tool(arguments, max_items, check, send)), 200
    return failure(request_id, METHOD_NOT_FOUND, "method not found"), 200
