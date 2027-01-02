# Files module

- `router.py`: composes the file API routers.
- `router_write.py`: multipart upload (single file, zip archive, zip entries extraction).
- `router_uploads.py`: one-time upload capability create and public `PUT /uploads/{token}`.
- `router_listing.py`: list/search/filter/sort, metadata get, delete.
- `router_download.py`: original/stored/zip download, byte ranges, ETag, multi-file bundle zip.
- `common.py`: retention/transform validation, dedupe lookup/lock keys, URL resolution, shared helpers.
- `upload.py`, `upload_bundle.py`, `upload_entries.py`: upload orchestration by mode.
- `capability_create.py`, `capability_upload.py`, `staged_upload.py`, `finalize.py`, `cleanup_capabilities.py`: one-time upload URL lifecycle.
- `download_zip.py`: compressed-to-zip and bundle zip preparation.
- `selector.py`: provider eligibility/selection and usage accounting.
- `storage/`: filesystem/S3/backblaze adapters and factory.
- `worker.py`: retention cleanup (expired/idle) and upload-capability/staging cleanup.

## One-time upload URL flow
1. Authenticated consumer (`files:write`) creates a capability via `POST /api/v1/files/upload-urls`.
2. Service stores hashed token + constraints and returns one-time URL `/api/v1/uploads/{token}`.
3. Public client `PUT`s raw bytes to URL. Service acquires atomic DB lease, validates constraints, stages object via selected provider adapter.
4. Service finalizes DB record (`FileObject` + capability completed) in transaction; on failure it releases lease and deletes staging object for retry.
5. Completed/expired capabilities cannot be reused; worker cleans abandoned staging/expired rows.
