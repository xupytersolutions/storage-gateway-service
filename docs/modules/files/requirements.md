# Files requirements

- Uploads are tenant-isolated and authenticated by app API key scope (`files:write/read/delete`).
- Upload path selects an eligible provider (enabled, healthy-preferred, priority, file-size limit, quota) using DB usage aggregates.
- Dedupe per app SHA-256 supports allow/reuse/reject; reuse/reject is race-safe per `(application_id, sha256)`.
- On provider upload failure, mark provider unhealthy; auto-switch retries next eligible provider when enabled, else return 503.
- Public/private visibility enforced by app policy; private downloads require read scope and return private cache headers; public downloads are anonymous byte-only with stable URL and immutable cache headers.
- Metadata GET returns `Cache-Control: no-store`; downloads support ETag/If-None-Match (304), single Range (206/416), and Accept-Ranges.
- Retention supports `keep|expires_at|idle` with system max caps; `last_accessed_at` is debounced on byte reads. Cleanup worker removes expired/idle objects and marks records expired (idempotent, logged).
- Correct error codes: 413 too large, 507 quota exhausted, 503 no eligible provider, 409 duplicate (reject mode).
