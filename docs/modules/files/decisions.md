# Files decisions

- Capability tokens are random opaque secrets; only SHA-256 hash is stored. Token appears once in create response.
- Public upload uses `PUT` raw body so any client can upload without multipart/signature complexity.
- Lease is a DB row lock/state transition (`status=uploading`, lease_owner, lease_expires_at) guarded by `SELECT FOR UPDATE`; this gives atomic acquire across workers/processes.
- Staging uses provider object key `uploads/{capability_id}/{lease_owner}`; final FileObject storage key remains the staged key after successful DB finalize (no cross-storage copy). Failed attempts delete staged object and clear lease.
- Finalize transaction creates FileObject and marks capability completed atomically in Postgres. Provider cleanup is best-effort after commit/rollback as needed.
- Duplicate handling follows capability policy (`allow/reuse/reject`) and uses existing app+sha advisory lock during finalize.
- Tokens are redacted from request logs by path normalization middleware.
