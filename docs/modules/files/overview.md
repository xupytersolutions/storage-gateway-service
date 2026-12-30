# Files module

- `router.py`: upload/list/get/delete/download endpoints (tenant+scope enforced) and public capability upload endpoint.
- `service.py`: upload orchestration, dedupe/retention validation, URL resolution, upload-capability create/lease/finalize/cleanup.
- `selector.py`: provider eligibility/selection and usage accounting.
- `storage/`: filesystem/S3 adapters and factory.
- `worker.py`: retention cleanup (expired/idle) and upload-capability/staging cleanup.

## One-time upload URL flow
1. Authenticated consumer (`files:write`) creates capability via `POST /files/upload-urls`.
2. Service stores hashed token + constraints and returns one-time URL `/api/v1/uploads/{token}`.
3. Public client `PUT`s raw bytes to URL. Service acquires atomic DB lease, validates constraints, stages object via selected provider adapter.
4. Service finalizes DB record (FileObject + capability completed) in transaction; on failure it releases lease and deletes staging object for retry.
5. Completed/expired capabilities cannot be reused; worker cleans abandoned staging/expired rows.
