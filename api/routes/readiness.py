from fastapi import APIRouter

router = APIRouter()


@router.get("/")
async def hello():
    return {"message": "Hello, World!"}


@router.get("/readiness")
async def readiness():
    return {"status": "ok"}
