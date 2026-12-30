from fastapi import APIRouter

from app.modules.applications.router_admin import router as applications_admin_router
from app.modules.auth.router import router as auth_router
from app.modules.files.router import public_upload_router
from app.modules.files.router import router as files_router
from app.modules.overview.router import router as overview_router
from app.modules.providers.router_admin import router as providers_admin_router

api_router = APIRouter()
api_router.include_router(auth_router)
api_router.include_router(applications_admin_router)
api_router.include_router(providers_admin_router)
api_router.include_router(files_router)
api_router.include_router(public_upload_router)
api_router.include_router(overview_router)
