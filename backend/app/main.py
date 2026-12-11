from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.core.config import Settings
from app.core.database import create_application_pool

settings = Settings()


@asynccontextmanager
async def lifespan(application: FastAPI):
    if settings.app_database_url is None:
        yield
        return
    with create_application_pool(settings) as pool:
        application.state.database_pool = pool
        yield


app = FastAPI(title=settings.app_name, lifespan=lifespan)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
