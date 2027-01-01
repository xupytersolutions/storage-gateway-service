from fastapi import APIRouter

from app.modules.files.router_download import router as download_router
from app.modules.files.router_listing import router as listing_router
from app.modules.files.router_uploads import (
    public_upload_router,
)
from app.modules.files.router_uploads import (
    router as uploads_router,
)
from app.modules.files.router_write import router as write_router

router = APIRouter()
router.include_router(uploads_router)
router.include_router(write_router)
router.include_router(listing_router)
router.include_router(download_router)

__all__ = ["public_upload_router", "router"]
