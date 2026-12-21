from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from web import account, auth, library, personal, reading, study
from web.views import ROOT, render

app = FastAPI()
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
