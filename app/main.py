from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .db import init_db
from .routers import auth_routes, public, staff

WEB = Path(__file__).parent / "web"



@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="Polling-Station Results Verification & Tally", version="0.1.0",
              description="Unofficial verification and tally tool. It does not declare winners.",
              lifespan=lifespan)


app.include_router(auth_routes.router)
app.include_router(staff.router)
app.include_router(public.router)
app.include_router(public.agent_router)
app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(WEB / "dashboard.html")


@app.get("/staff", include_in_schema=False)
def staff_app():
    return FileResponse(WEB / "workbench.html")


@app.get("/agent", include_in_schema=False)
def agent_app():
    return FileResponse(WEB / "agent.html")


@app.get("/manifest.webmanifest", include_in_schema=False)
def manifest():
    return FileResponse(WEB / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js", include_in_schema=False)
def sw():
    return FileResponse(WEB / "sw.js", media_type="application/javascript")


@app.get("/healthz", include_in_schema=False)
def health():
    return {"ok": True}
