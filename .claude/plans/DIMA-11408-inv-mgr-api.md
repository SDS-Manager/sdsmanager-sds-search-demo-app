# DIMA-11408 — INV MGR API (gateway)

- **Task:** https://work.sdsmanager.com/task/DIMA-11408
- **This file covers the gateway only.** The full design, the backend plan and the release notes are kept with the backend code.

## Goal

Let a customer read and change its own SDS library from its own systems, through a public REST API under `/inv-mgr/v1`.

## What the gateway does

- Adds one router, `backend/app/api/inv_mgr.py`, with 33 operations. The existing `/sds` routes are not changed.
- Decides nothing about access itself: it forwards the customer's key (header `X-INV-MGR-API-KEY`) to the backend, which decides. The key belongs to one user of one company and has scopes (area + read or write).
- Translates between the public contract and the backend:
  - camelCase field names;
  - SDS ids are opaque tokens, never database numbers;
  - one error shape, `{ "message": ..., "details": ... }`, built from a fixed list of known errors. Anything else from the backend becomes a generic error.
- Strict input: unknown query parameters and unknown body fields are refused.
- Limits body sizes per route and applies rate limits on every route.
- Docs page (`/docs`) has two sections: **SDS Database API** (the existing routes) and **INV MGR API**.

## Operations (paths under `/inv-mgr/v1`)

| Area | Operations |
|---|---|
| Account | `GET /me` |
| Locations | `GET /locations`, `POST /locations`, `PATCH /locations/{id}` |
| Products | `GET /products`, `PATCH /products/{id}`, `POST /products/{id}/move`, `…/copy`, `…/archive`, `…/restore`, `…/use-newer-sds`, `…/dismiss-newer-sds` |
| SDS data and files | `POST /products/sds`, `GET /files/{token}` |
| Add a product | `POST /products/by-sds-id`, `POST /products/by-url`, `POST /products/by-pdf`, `GET /products/uploads/{uploadId}` |
| Global SDS search | `GET /sds-search` |
| SDS requests | `GET /sds-requests`, `GET /sds-requests/{id}`, `POST /sds-requests`, `POST /sds-requests/{id}/match` |
| Product lists | `GET /product-lists`, `GET /product-lists/{id}`, `GET /product-lists/{id}/items`, `POST /product-lists` |
| Compliance | `GET /restricted-list-hits`, `GET /audit-logs` |
| Risk and substitution | `GET /risk-assessments`, `GET /risk-assessments/{id}`, `GET /substitutions`, `GET /substitutions/{id}` |

## Design decisions

| Decision | Chosen | Rejected, and why |
|---|---|---|
| Where the rules live | In the backend. The gateway only translates and limits. | Rules in both places: they drift apart. |
| SDS ids | Opaque tokens in and out. A value that is not a valid token is refused before the backend is called. | Database numbers: they let a client guess neighbours. |
| Errors | A fixed list of public errors. | Passing backend errors through: leaks internal wording. |
| Unknown input | Refused. | Ignored: hides mistakes in a client's integration. |
| Large uploads | Only two routes accept a large body (PDF upload, product-list upload). The key is checked with the backend before the body is read. | One large limit for all routes. |
| Writes that must not be repeated | If the answer is lost after the request was sent, the client gets "outcome unknown" instead of a plain "try again". | A generic retryable error: invites duplicates. |
| Download links | Built from the configured public address only. | Built from the incoming request's host. |

## Settings

All new settings start with `INV_MGR_` in `backend/app/core/config.py` and have defaults.

`PUBLIC_BASE_URL` (the public address of the API, e.g. `https://api.example.com`) **must be set** in every environment that is not local:

- empty: `POST /products/sds` answers 503 there (it cannot build download links);
- not an https origin without a path: the app does not start.

## Manual steps at release

- Set `PUBLIC_BASE_URL` in every non-local environment **before** deploying.
- Route `/inv-mgr/` to this app at the edge, the same way as `/sds`.
- Allow the larger request body on `/inv-mgr/` (PDF upload and product-list upload) and the longer read timeout on `/inv-mgr/v1/products/by-url`.
- Rebuild the image (one dependency version changed).
- Release the backend first.

## Outside review (2026-12-12)

Two outside reviewers read this PR. Fixed in the gateway:

- The product-list upload checks the declared length and the key before it reads the body; rows are checked once.
- The product list is forwarded compactly, never larger than what was received; "too large" from the backend is answered as an invalid request.
- Unknown query parameters are refused on all 33 operations by default; `POST /products/sds` refuses fields other than `ids`.
- A write that must not be repeated answers 504 "outcome unknown" when the answer is lost after sending (read timeout, read error, closed connection). Failures before sending stay 503.
- Download links come from `PUBLIC_BASE_URL` only.
- Values from the backend are shape-checked before they are passed on (SDS ids, required scope, reset time, `Retry-After`).

Added after the review (owner's decision, 2026-12-12):

- One product-list upload in progress per company. The backend refuses a second one; the gateway passes it on as 409 `PRODUCT_LIST_IN_PROGRESS` with `details.productListId` (null while another call is still storing its list). Lists made in the Inventory Manager app do not count.
- A plan without an SDS limit takes at most 30,000 rows per call (the backend's number; the gateway only documents it).

Not built, waiting for a decision: a cap on how many large bodies one process holds at once; treating `by-url` as a write that must not be repeated; operation ids for accepted writes.

## Test plan

- `pytest` in `backend/`: every operation (success, each mapped error, unknown input refused), body limits, id translation, the docs page groups, and that the `/sds` routes, their errors and their limits are unchanged.
- Lint: black, isort, flake8.
- Not covered by automated tests: a run through the real edge proxy with a real backend. That is done on staging before release.
