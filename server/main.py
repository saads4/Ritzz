"""RITZZ Core: the FastAPI application that serves the collaborative IDE."""
import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .agentcore.runner import runner
from .config import settings
from .db import init_database
from .realtime.hub import hub
from .routers import agent, auth, files, sockets, vcs, workspaces

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
)
log = logging.getLogger("ritzz")

@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Prepare storage and let synchronous code publish to the event loop."""
    init_database()
    loop = asyncio.get_running_loop()
    hub.bind_loop(loop)
    runner.bind_loop(loop)
    log.info(
        "RITZZ Core ready — database=%s",
        "sqlite" if settings.is_sqlite else "postgresql",
    )
    yield


app = FastAPI(
    title="RITZZ Core",
    description="Backend for RITZZ — Your Collaborative AI Coding Environment.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

for module in (auth, workspaces, files, agent, vcs, sockets):
    app.include_router(module.router)


@app.get("/health")
def health() -> dict:
    """Liveness probe, also handy for checking configuration from a shell."""
    return {
        "ok": True,
        "service": "ritzz-core",
        "database": "sqlite" if settings.is_sqlite else "postgresql",
        "model": settings.model,
        "workspaces_dir": str(settings.workspaces_dir),
    }
