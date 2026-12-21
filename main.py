from fastapi import FastAPI, Request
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


@app.get("/settings")
def settings(request: Request):
    return render(request, "settings")


@app.get("/{page:path}")
def development(request: Request, page: str):
    return render(request, "development", status_code=404, title="Page not found")
