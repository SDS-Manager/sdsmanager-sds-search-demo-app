# DIMA-11482 — python-multipart 0.0.6 upgrade + upload guard

- Task: https://work.sdsmanager.com/task/DIMA-11482
- PR: SDS-Manager/sdsmanager-sds-search-demo-app#119 (hotfix/DIMA-11482 → main)

## Goal

Remove the python-multipart 0.0.6 advisories (Content-Type ReDoS and later
parser DoS CVEs) from `POST /sds/upload/` without changing the production
Python version (python:3.10.13, `backend/Dockerfile.base`).

## Design

1. Pin `python-multipart==0.0.32`, the newest release that installs on
   Python 3.10 (0.0.33+ require Python >= 3.11).
2. `UploadGuardMiddleware` (`backend/app/upload_guard.py`) runs before
   FastAPI parses the form and refuses, without reading the body:
   - no API key header and no allowed Origin → 403 (same rule as
     `get_api_key`, via the shared `resolve_api_key`);
   - a body that is not `multipart/form-data` → 415 (a file can only be
     sent as multipart, so such a request could never succeed);
   - a body above `20 * SDS_MAX_FILE_SIZE + 25 * 8 * 4224` bytes
     (105,702,400 with the 5 MB default) → 413, by Content-Length and by
     counting streamed bytes.
   Added before `CORSMiddleware` so its answers keep CORS headers.
   The guard finds the upload by the router's own matching, so path
   spellings Starlette routes to it (e.g. a trailing `%0A`) are guarded.
3. `LimitedMultiPartParser` backports Starlette 0.40's 1 MB limit on
   multipart text fields (CVE-2024-47874) to the pinned Starlette 0.27
   (text part over 1 MB → 400) and closes spooled files when parsing stops
   for any reason.

## Options rejected

- FastAPI 0.115.6 / Starlette 0.41.3 (keeps pydantic 1): resolves on
  Python 3.10 and the 18 old tests pass, but it is a framework jump for a
  production hotfix with little test cover → follow-up.
- python-multipart 0.0.35+: needs Python 3.11 → follow-up with a base
  image change.

## Fix round 2026-12-18

Round-1 review (Codex) found:
- GHSA-qj86-fwff-p8c8 / CVE-2026-149228 (published 2026-12-17): linear
  per-byte CPU DoS in the multipart and urlencoded parsers, fixed in
  0.0.35 (Python >= 3.11). Mitigated, not fixed: urlencoded bodies never
  reach the parser on this route any more, multipart bodies are capped.
- Starlette 0.27 buffers multipart text fields without a limit
  (CVE-2024-47874, fixed in 0.40.0). Closed by the 1 MB text-part
  backport (measured before: one 100 MB text field = 8 s CPU).
- Tests could not detect a regression; version floor was 0.0.31. Floor is
  now 0.0.32 and the guard tests fail without the middleware.

Not achievable here: the API key is not validated by this gateway (any
non-empty header passes, the upstream API checks it), so the 403 only
stops requests that carry neither a key header nor an allowed Origin.

Gate iteration 2 (Codex) found: a trailing-newline path bypassed the
first guard version, text fields could still use the whole cap, a
streamed 413 left spooled files to the finaliser, and the streamed test
sent one ASGI message. All four fixed with tests.

Follow-ups: Python 3.11 base image + python-multipart 0.0.36; FastAPI /
Starlette >= 0.40 upgrade; merge-back to rc and develop (they pin 0.0.6).

## Test plan

- `cd backend && python -m unittest discover -s tests -t .` on Python 3.10.13
- Guard tests fail with the middleware removed (4 failures) and pass with it.
- Manual: uvicorn locally, curl a too-large and a chunked too-large upload
  (413), no key (403), urlencoded (415), small PDF (reaches upstream).
