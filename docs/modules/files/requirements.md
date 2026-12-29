# Files requirements

- Uploads are tenant-isolated and authenticated by app API key scope (`files:write/read/delete`).
- Upload path selects an eligible provider (enabled, healthy-preferred, priority, file-size limit, quota) using DB usage aggregates.
- Dedupe per app SHA-256 supports allow/reuse/reject.
- On provider upload failure, mark provider unhealthy; auto-switch retries next eligible provider when enabled, else return 503.
- Public/private visibility enforced; private downloads require read scope; public downloads anonymous.
- Correct error codes: 413 too large, 507 quota exhausted, 503 no eligible provider, 409 duplicate (reject mode).
