# Files requirements

- Uploads are tenant-isolated and authenticated by app API key scope (`files:read/write/delete`).
- Upload path selects an eligible provider (enabled, healthy-preferred, priority, file-size limit, quota) using DB usage aggregates.
- Dedupe per app SHA-256 supports allow/reuse/reject; reuse/reject is race-safe per `(application_id, sha256)`.
- On provider upload failure, mark provider unhealthy; auto-switch retries next eligible provider when enabled, else return 503.
- Public/private visibility enforced by app policy; private downloads require read scope and return private cache headers; public downloads are anonymous byte-only with stable URL and immutable cache headers.
- Metadata GET returns `Cache-Control: no-store`; downloads support ETag/If-None-Match (304), single Range (206/416), and Accept-Ranges.
- Retention supports `keep|expires_at|idle` with system max caps; `last_accessed_at` is debounced on byte reads. Cleanup worker removes expired/idle objects and marks records expired (idempotent, logged).
- Correct error codes: 413 too large, 507 quota exhausted, 503 no eligible provider, 409 duplicate (reject mode).

## Temporary upload URLs (one-time capability)
- `POST /api/v1/files/upload-urls` requires `files:write`; creates a capability with bounded expiry (<= global max/default) and max size (<= global upload max), exact-match content-type allowlist, filename/visibility/dedupe/retention policy.
- Response returns upload URL containing an opaque token (shown once) and capability metadata; only token hash is stored.
- `PUT /api/v1/uploads/{token}` is public (no app credentials); token is the sole authorization. Accepts raw binary body.
- Server enforces absolute expiry, exact content-type allowlist, and max size before/while accepting body.
- Atomic Postgres lease (`SELECT ... FOR UPDATE` + lease owner/expiry) prevents concurrent uploads. Busy lease => 409; stale/expired lease may be retried.
- Upload is staged to provider storage, then finalized in DB transaction; on failure staging is cleaned and lease released for retry. Completed capability is never reusable/overwritable.
- Expired capabilities are rejected (410) regardless of upload state. Cleanup removes expired capabilities and abandoned staging objects.
- Capability tokens are redacted from application logs.
