# Providers requirements

- Admin can CRUD storage providers (filesystem/s3/backblaze) with DB-managed config and encrypted secrets (write-only).
- Provider records include enabled flag, priority, max_file_size_bytes, max_total_bytes, health_status, last_health_at.
- Admin can trigger provider health check; result is persisted (healthy/unhealthy) with timestamp.
- Selection for uploads considers only enabled providers, ordered by priority then age; skips providers over file-size limit or quota (used_bytes + file > max_total_bytes).
- On upload failure or unhealthy provider, auto-switch moves to next eligible provider when `auto_switch=true`; when false, upload fails.
- Errors: 413 when file too large for limits, 507 when no eligible provider has quota, 503 when no eligible provider available/upload failed, 400 when not configured.
- Provider selection/failover is logged without secrets.
