from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from web import account, auth, library, personal, reading, study
from web.views import ROOT, render

app = FastAPI()


@app.middleware("http")
async def require_sign_in(request: Request, call_next):
    if request.scope["path"] in {"/login", "/favicon.ico", "/static/reader.svg", "/static/css/style.css"}:
        return await call_next(request)

    reader = None
    if request.cookies.get(auth.SESSION_COOKIE):
        reader = await run_in_threadpool(auth.session_reader, request)
    if reader is None:
        if request.method in {"GET", "HEAD"} or request.headers.get("sec-fetch-mode") == "navigate":
            return auth.sign_in_required(request)
        return Response(status_code=401)

    request.state.reader = reader
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
app.include_router(auth.router)
app.include_router(library.router)
app.include_router(account.router)
app.include_router(reading.router)
app.include_router(personal.router)
app.include_router(study.router)


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(ROOT / "static/favicon.ico", media_type="image/x-icon",
                        headers={"Cache-Control": "public, max-age=86400"})


@app.get("/{page:path}")
def development(request: Request, page: str):
    return render(request, "development", status_code=404, title="Page not found")
