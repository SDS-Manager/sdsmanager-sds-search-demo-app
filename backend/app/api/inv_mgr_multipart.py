"""The multipart body of `POST /inv-mgr/v1/products/by-pdf` (DIMA-11408).

Read by the route itself, after the key check: FastAPI parses `File` /
`Form` parameters before it runs the dependencies, so a declared form
would buffer the whole upload of a caller without a key. Here the body
is capped before it is read (`Content-Length`) and while it is read
(reading stops once over). File names and contents are never logged.

Never handed to Starlette's `MultiPartParser` (python-multipart 0.0.6):
its `Content-Type` and part-header parsing take exponential time on
crafted input (CVE-2024-24762), and it logs one warning per byte after
the closing boundary (CVE-2024-53981). Instead `Content-Type` must match
a strict, linear pattern, and the body is split here with plain `bytes`
operations (no regex on the client's bytes) into exactly the parts this
route takes; anything else is 400 with nothing logged.

Checked as sdsadmin checks it (inv_mgr_api/upload_views.py
`read_multipart`), under the public names: exactly one `file` part and
one `locationId` text part of digits, nothing else. Then the size and
the PDF signature, so obvious junk never travels upstream; the page
count and whether the PDF opens are sdsadmin's checks.
"""

import re
from dataclasses import dataclass

from starlette import status
from starlette.requests import Request

from app.core.config import settings
from app.exceptions.inv_mgr import INVALID_REQUEST, InvMgrAPIError

FILE_PART = "file"
LOCATION_PART = "locationId"
PARTS = frozenset({FILE_PART, LOCATION_PART})
# sdsadmin's LOCATION_ID_TEXT; the range is sdsadmin's check.
MAX_LOCATION_ID_DIGITS = 10
LOCATION_ID_TEXT = re.compile(rb"[0-9]{1,%d}" % MAX_LOCATION_ID_DIGITS)
# A text part longer than this is refused before it is looked at: the
# only text part this route takes is `locationId`.
MAX_TEXT_PART_BYTES = MAX_LOCATION_ID_DIGITS
PDF_MAGIC = b"%PDF-"
# Parts taken before giving up (400 `body`): enough to see a repeated or
# an unknown part and name it. As Starlette's `max_files` / `max_fields`
# were here before.
MAX_FILE_PARTS = 4
MAX_TEXT_PARTS = 4
# sdsadmin's `reason` values (upload_views.py).
TOO_LARGE = "too_large"
NOT_A_PDF = "not_a_pdf"

# RFC 2046 boundary: 1 to 70 of `bchars`; a space only inside quotes and
# never last. Media type and parameter name case-insensitive; one
# `boundary` parameter, nothing else. No nested quantifier: linear time.
_BCHAR = r"0-9A-Za-z'()+_,\-./:=?"
CONTENT_TYPE = re.compile(
    r"multipart/form-data[ \t]*;[ \t]*boundary="
    rf'(?:"(?P<quoted>[{_BCHAR} ]{{0,69}}[{_BCHAR}])"'
    rf"|(?P<token>[{_BCHAR}]{{1,70}}))[ \t]*",
    re.IGNORECASE,
)
# The longest legal header is 102 characters (quoted 70-character
# boundary); this leaves room for the spaces the pattern allows. Longer
# is refused before the pattern runs.
MAX_CONTENT_TYPE_LENGTH = 200
# Largest header block of one part: h11's
# DEFAULT_MAX_INCOMPLETE_EVENT_SIZE (16 KiB), the limit uvicorn puts on
# the header block of a whole HTTP request.
MAX_PART_HEADER_BYTES = 16 * 1024
_CRLF = b"\r\n"
# RFC 7230 token characters (a header or parameter name).
_TOKEN = frozenset(
    "!#$%&'*+-.^_`|~0123456789"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
)


class _BodyTooLarge(Exception):
    """Raised from the capped stream once the body passes the cap."""


@dataclass
class _Part:
    name: str
    is_file: bool
    start: int
    end: int


def _invalid(field: str, reason: str | None = None) -> InvMgrAPIError:
    details = {"field": field or "body"}
    if reason:
        details["reason"] = reason
    return InvMgrAPIError(
        status.HTTP_400_BAD_REQUEST, INVALID_REQUEST, details
    )


def max_body_bytes() -> int:
    """The whole multipart body: the PDF cap plus room for the part
    headers, boundaries and `locationId`."""
    return (
        settings.INV_MGR_MAX_PDF_BYTES + settings.INV_MGR_MAX_JSON_BODY_BYTES
    )


def _boundary(request: Request) -> bytes:
    """The boundary of a strict `multipart/form-data` Content-Type, or
    400 `body`."""
    header = request.headers.get("content-type", "")
    if len(header) > MAX_CONTENT_TYPE_LENGTH:
        raise _invalid("body")
    match = CONTENT_TYPE.fullmatch(header)
    if match is None:
        raise _invalid("body")
    return (match["quoted"] or match["token"]).encode("ascii")


def _declared_too_large(request: Request) -> bool:
    declared = request.headers.get("content-length")
    if declared is None:
        return False
    try:
        return int(declared) > max_body_bytes()
    except ValueError:
        raise _invalid("body")


def pdf_upload_boundary(request: Request) -> bytes:
    """The headers of a by-pdf request, checked without reading the body:
    the boundary, or 400 INVALID_REQUEST (`body`; `file` + `too_large`
    when `Content-Length` is over the cap)."""
    boundary = _boundary(request)
    if _declared_too_large(request):
        raise _invalid(FILE_PART, TOO_LARGE)
    return boundary


async def _capped_stream(request: Request, limit: int):
    read = 0
    async for chunk in request.stream():
        read += len(chunk)
        if read > limit:
            raise _BodyTooLarge("body over the cap")
        yield chunk


async def _read_capped(request: Request) -> bytearray:
    body = bytearray()
    try:
        async for chunk in _capped_stream(request, max_body_bytes()):
            body += chunk
    except _BodyTooLarge:
        raise _invalid(FILE_PART, TOO_LARGE)
    return body


def _delimiter_end(body: bytearray, at: int, dash: bytes) -> int | None:
    """Where the line of a delimiter `dash` found at `at` ends (after its
    CRLF, or after `--` for the closing one), or None when `dash` is only
    the start of a longer line (part of the content). RFC 2046 allows
    spaces and tabs before the CRLF."""
    pos = at + len(dash)
    if body[pos : pos + 2] == b"--":
        return pos + 2
    while body[pos : pos + 1] in (b" ", b"\t"):
        pos += 1
    if body[pos : pos + 2] == _CRLF:
        return pos + 2
    return None


def _next_delimiter(
    body: bytearray, start: int, dash: bytes, first: bool
) -> tuple[int, int]:
    """(where the content before the next delimiter ends, where the
    delimiter line ends). The first delimiter may open the body without a
    CRLF; every other is CRLF + `--boundary`. A match that is not a whole
    delimiter line is content, and the search goes on after it."""
    if first and body.startswith(dash):
        end = _delimiter_end(body, 0, dash)
        if end is not None:
            return 0, end
    delimiter = _CRLF + dash
    at = body.find(delimiter, start)
    while at >= 0:
        end = _delimiter_end(body, at + 2, dash)
        if end is not None:
            return at, end
        at = body.find(delimiter, at + 1)
    raise _invalid("body")


def _parameter_value(value: str, pos: int) -> tuple[str, int]:
    """A parameter value at `pos`: a quoted string (backslash escapes the
    next character) or a token. Returns the value and the position after
    it."""
    if value[pos : pos + 1] != '"':
        end = pos
        while end < len(value) and value[end] in _TOKEN:
            end += 1
        if end == pos:
            raise _invalid("body")
        return value[pos:end], end
    out = []
    pos += 1
    while pos < len(value):
        char = value[pos]
        if char == "\\":
            if pos + 1 >= len(value):
                break
            out.append(value[pos + 1])
            pos += 2
        elif char == '"':
            return "".join(out), pos + 1
        else:
            out.append(char)
            pos += 1
    raise _invalid("body")


def _skip_spaces(value: str, pos: int) -> int:
    while pos < len(value) and value[pos] in " \t":
        pos += 1
    return pos


def _content_disposition(value: str) -> tuple[str, bool]:
    """`form-data` with a `name` and an optional `filename` and
    `filename*`, parsed by hand: (name, has a filename). .NET's
    `MultipartFormDataContent` always sends `filename*` next to
    `filename`; neither value is used. Anything else (another type,
    another parameter, a repeat) is 400 `body`."""
    kind, _, rest = value.partition(";")
    if kind.strip(" \t").lower() != "form-data":
        raise _invalid("body")
    params: dict[str, str] = {}
    pos = 0
    while True:
        pos = _skip_spaces(rest, pos)
        if pos >= len(rest):
            break
        end = pos
        while end < len(rest) and rest[end] in _TOKEN:
            end += 1
        key = rest[pos:end].lower()
        if key not in ("name", "filename", "filename*") or key in params:
            raise _invalid("body")
        pos = _skip_spaces(rest, end)
        if rest[pos : pos + 1] != "=":
            raise _invalid("body")
        params[key], pos = _parameter_value(rest, _skip_spaces(rest, pos + 1))
        pos = _skip_spaces(rest, pos)
        if pos < len(rest):
            if rest[pos] != ";":
                raise _invalid("body")
            pos += 1
    if "name" not in params:
        raise _invalid("body")
    return params["name"], "filename" in params or "filename*" in params


def _part_headers(block: bytes) -> tuple[str, bool]:
    """The part's name and whether it is a file, from its header block
    (CRLF-separated lines, no continuation lines). Headers other than
    `Content-Disposition` are ignored; it must be there exactly once."""
    disposition = None
    for line in block.decode("latin-1").split("\r\n"):
        name, colon, value = line.partition(":")
        if (
            not colon
            or not name
            or any(char not in _TOKEN for char in name)
            or "\r" in value
            or "\n" in value
        ):
            # Also a continuation line: it starts with a space or a tab.
            raise _invalid("body")
        if name.lower() == "content-disposition":
            if disposition is not None:
                raise _invalid("body")
            disposition = value
    if disposition is None:
        raise _invalid("body")
    return _content_disposition(disposition)


def _split(body: bytearray, boundary: bytes) -> list[_Part]:
    """The parts of the body, as offsets into it (nothing copied). The
    closing delimiter may be followed by one CRLF and nothing else."""
    dash = b"--" + boundary
    parts: list[_Part] = []
    files = texts = 0
    _, pos = _next_delimiter(body, 0, dash, first=True)
    while True:
        if body[pos - 2 : pos] == b"--":
            if body[pos:] not in (b"", _CRLF):
                raise _invalid("body")
            return parts
        if body[pos : pos + 2] == _CRLF:
            raise _invalid("body")  # no header at all
        limit = pos + MAX_PART_HEADER_BYTES + 4
        end_of_headers = body.find(_CRLF + _CRLF, pos, limit)
        if end_of_headers < 0:
            raise _invalid("body")
        name, is_file = _part_headers(bytes(body[pos:end_of_headers]))
        start = end_of_headers + 4
        end, pos = _next_delimiter(body, start, dash, first=False)
        if is_file:
            files += 1
        else:
            texts += 1
            if end - start > MAX_TEXT_PART_BYTES:
                raise _invalid(name)
        if files > MAX_FILE_PARTS or texts > MAX_TEXT_PARTS:
            raise _invalid("body")
        parts.append(_Part(name, is_file, start, end))


def _checked(body: bytearray, parts: list[_Part]) -> tuple[bytes, int]:
    unknown = sorted({part.name for part in parts} - PARTS)
    if unknown:
        raise _invalid(unknown[0])
    files = [part for part in parts if part.name == FILE_PART]
    if len(files) != 1 or not files[0].is_file:
        raise _invalid(FILE_PART)
    locations = [part for part in parts if part.name == LOCATION_PART]
    if len(locations) != 1 or locations[0].is_file:
        raise _invalid(LOCATION_PART)
    location = bytes(body[locations[0].start : locations[0].end])
    if not LOCATION_ID_TEXT.fullmatch(location):
        raise _invalid(LOCATION_PART)
    file = files[0]
    if file.end - file.start > settings.INV_MGR_MAX_PDF_BYTES:
        raise _invalid(FILE_PART, TOO_LARGE)
    if body[file.start : file.start + len(PDF_MAGIC)] != PDF_MAGIC:
        raise _invalid(FILE_PART, NOT_A_PDF)
    return bytes(memoryview(body)[file.start : file.end]), int(location)


async def read_pdf_upload(
    request: Request, boundary: bytes
) -> tuple[bytes, int]:
    """The PDF bytes and the location id of a by-pdf request whose
    headers passed `pdf_upload_boundary`, or 400 INVALID_REQUEST with
    `details.field` (`body`, `file`, `locationId` or an unknown part's
    name) and, for the file checks, `details.reason` (`too_large`,
    `not_a_pdf`)."""
    body = await _read_capped(request)
    return _checked(body, _split(body, boundary))
