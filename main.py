import logging
from fastapi import FastAPI
from logging import getLogger
from api.routes.api import router as api_router
from dotenv import load_dotenv

_file_handler = logging.FileHandler("logs/app.log", encoding="utf-8")
_file_handler.setFormatter(
    logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
)
logging.basicConfig(
    level=logging.INFO, handlers=[logging.StreamHandler(), _file_handler]
)
logger = getLogger(__name__)
load_dotenv()


def main() -> FastAPI:
    app = FastAPI()
    app.include_router(api_router)
    return app


app = main()
