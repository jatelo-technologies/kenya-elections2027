from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .db import init_db
from .routers import admin, auth_routes, geo, public, staff

WEB = Path(__file__).parent / "web"



def _bootstrap_admin():
    from sqlalchemy import func, select
    from .config import settings
    from .db import SessionLocal
    from .models import Role, User
    from .services import audit
    from .services.auth import create_user
    if not (settings.bootstrap_admin_user and settings.bootstrap_admin_password):
        return
    with SessionLocal() as db:
        if db.scalar(select(func.count(User.id))):
            return
        create_user(db, settings.bootstrap_admin_user, settings.bootstrap_admin_password, Role.ADMIN)
        audit.log(db, "system", "user.bootstrap_admin", settings.bootstrap_admin_user)
        db.commit()


def _publish_snapshot_once():
    from .db import SessionLocal
    from .services import tally
    with SessionLocal() as db:
        tally.build_snapshot(db)
        db.commit()


async def _snapshot_loop(interval: int):
    import asyncio
    import logging
    while True:
        try:
            await asyncio.get_running_loop().run_in_executor(None, _publish_snapshot_once)
        except Exception:  # keep the loop alive; the failure is logged
            logging.exception("snapshot publish failed")
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(_: FastAPI):
    import asyncio
    from .config import settings
    init_db()
    _bootstrap_admin()
    if settings.autoload_registry:
        from .db import SessionLocal
        from .services import registry
        with SessionLocal() as db:
            registry.autoload_bundled(db)
    task = asyncio.create_task(_snapshot_loop(settings.snapshot_interval)) if settings.snapshot_interval > 0 else None
    yield
    if task:
        task.cancel()


app = FastAPI(title="Kenya Elections 2027", version="0.1.0",
              description="Polling-station results verification and tally for the Kenya 2027 general election.",
              lifespan=lifespan)


app.include_router(auth_routes.router)
app.include_router(staff.router)
app.include_router(admin.router)
app.include_router(geo.router)
app.include_router(public.router)
app.include_router(public.agent_router)
app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(WEB / "dashboard.html")


@app.get("/admin", include_in_schema=False)
def admin_app():
    return FileResponse(WEB / "workbench.html")


@app.get("/staff", include_in_schema=False)
def staff_redirect():
    return RedirectResponse("/admin")


@app.get("/agent", include_in_schema=False)
def agent_app():
    return FileResponse(WEB / "agent.html")


_APPS = {
    "public": {"name": "Kenya Elections 2027", "short_name": "Kenya Elections 2027", "start_url": "/", "scope": "/"},
    "staff": {"name": "Kenya Elections 2027 Workbench", "short_name": "KE 2027 Staff", "start_url": "/admin", "scope": "/admin"},
    "agent": {"name": "Kenya Elections 2027 Upload", "short_name": "KE 2027 Upload", "start_url": "/agent", "scope": "/agent"},
}


@app.get("/manifest/{name}.webmanifest", include_in_schema=False)
def manifest(name: str):
    from fastapi import HTTPException
    if name not in _APPS:
        raise HTTPException(404)
    m = {**_APPS[name], "display": "standalone", "background_color": "#f7f6f2", "theme_color": "#0b5cab",
         "icons": [
             {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
             {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
             {"src": "/static/icons/maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}]}
    return JSONResponse(m, media_type="application/manifest+json")


@app.get("/sw.js", include_in_schema=False)
def sw():
    return FileResponse(WEB / "sw.js", media_type="application/javascript")


@app.get("/healthz", include_in_schema=False)
def health():
    return {"ok": True}
