import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from app.db.mongodb import close_db, connect_db
from app.db.sqlite import init_sqlite
from app.routers import analytics, events, question_bank, quiz
from app.security import guard

logging.basicConfig(level=logging.INFO)

STATIC = Path(__file__).resolve().parent.parent / "static"

app = FastAPI(
    title="Adaptive Quiz API",
    description="AI-powered adaptive quiz backend for Open edX",
    version="0.1.0",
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


@app.on_event("startup")
async def startup():
    await connect_db()
    await init_sqlite()

@app.on_event("shutdown")
async def shutdown():
    await close_db()

app.include_router(quiz.router)
app.include_router(question_bank.router)
app.include_router(events.router)
app.include_router(analytics.router)


@app.get("/tracker.js", include_in_schema=False)
async def tracker_script():
    return FileResponse(STATIC / "tracker.js", media_type="text/javascript")


@app.get("/analytics.html", include_in_schema=False)
async def analytics_page():
    return FileResponse(STATIC / "analytics.html")
