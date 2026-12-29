from app.core.errors import AppError
from app.db.models import StorageProvider
from app.modules.files.storage.base import StorageError
from app.modules.files.storage.filesystem import FilesystemStorage
from app.modules.files.storage.s3 import S3Storage
from app.modules.providers.service import provider_secrets


def build_storage(provider: StorageProvider):
    cfg = provider.config or {}
    secrets = provider_secrets(provider)
    if provider.type == "filesystem":
        base = str(cfg.get("base_path") or "./data/storage")
        try:
            return FilesystemStorage(base)
        except OSError as e:
            raise StorageError(str(e)) from e
    if provider.type in {"s3", "backblaze"}:
        return S3Storage(
            bucket=str(cfg.get("bucket") or secrets.get("bucket") or ""),
            endpoint_url=str(cfg.get("endpoint_url") or secrets.get("endpoint_url") or "") or None,
            region=str(cfg.get("region") or secrets.get("region") or "us-east-1"),
            access_key_id=str(secrets.get("access_key_id") or secrets.get("key_id") or ""),
            secret_access_key=str(
                secrets.get("secret_access_key") or secrets.get("application_key") or ""
            ),
        )
    raise AppError("PROVIDER_NOT_CONFIGURED", message=f"Unsupported provider type: {provider.type}")
