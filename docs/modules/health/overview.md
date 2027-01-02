# Health module

- `router.py`: transport-only `/health` and `/ready` endpoints.
- `service.py`: database readiness probe with configured timeout and structured warning logs.
- `/health` stays process-only and always reports liveness.
- `/ready` returns 200 when dependencies are ready and 503 when degraded, using the shared response envelope.
