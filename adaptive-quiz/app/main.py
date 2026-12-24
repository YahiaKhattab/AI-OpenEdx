import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from app.db.mongodb import close_db, connect_db
from app.db.sqlite import init_sqlite
from app.routers import analytics, content, diagnostic, events, mistake_journal, question_bank, quiz, sessions, support
from app.security import guard

logging.basicConfig(level=logging.INFO)

STATIC = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    await connect_db()
    await init_sqlite()
    yield
    await close_db()


app = FastAPI(
    lifespan=lifespan,
    title="Adaptive Quiz API",
    description="AI-powered adaptive quiz backend for Open edX",
    version="1.0.0",
    redoc_url=None,
)
app.middleware("http")(guard)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://local.openedx.io",
        "http://apps.local.openedx.io",
        "http://localhost:8100",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


for part in (quiz, sessions, diagnostic, support, content, mistake_journal, question_bank, events, analytics):
    app.include_router(part.router)


@app.get("/tracker.js", include_in_schema=False)
async def tracker_script():
    return FileResponse(STATIC / "tracker.js", media_type="text/javascript")


@app.get("/analytics.html", include_in_schema=False)
async def analytics_page():
    return FileResponse(STATIC / "analytics.html")
