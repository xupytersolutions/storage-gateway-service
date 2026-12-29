# Files module

- `router.py`: upload/list/get/delete/download endpoints (tenant+scope enforced).
- `service.py`: upload orchestration, dedupe/retention validation, URL resolution.
- `selector.py`: provider eligibility/selection and usage accounting.
- `storage/`: filesystem/S3 adapters and factory.
- `worker.py`: retention cleanup (expired/idle) with provider object deletion.
