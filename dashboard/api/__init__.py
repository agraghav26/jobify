"""API router aggregation."""

from fastapi import APIRouter

from dashboard.api.jobs import router as jobs_router
from dashboard.api.companies import router as companies_router
from dashboard.api.scraper import router as scraper_router

api_router = APIRouter()
api_router.include_router(jobs_router)
api_router.include_router(companies_router)
api_router.include_router(scraper_router)
