# Providers module

- `router_admin.py`: admin CRUD + health-check endpoints (session + CSRF protected).
- `service.py`: provider persistence, secret encrypt/decrypt, health check execution.
- `schemas.py`: request/response models (secrets accepted on write, never returned).
- Storage adapters live under `modules/files/storage/` and are built via `factory.py`.
