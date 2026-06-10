from fastapi import APIRouter
from .readiness import router as readiness_router
from .agent import agent_router

router = APIRouter()
router.include_router(readiness_router, tags=["readiness"])
router.include_router(agent_router, tags=["agent"])
