import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import crud
from app.ai.claude import close_llm
from app.api.analysis import router as analysis_router
from app.api.assessments import router as assessments_router
from app.api.coaching import router as coaching_router
from app.api.dashboard import router as dashboard_router
from app.api.paper_imports import router as paper_imports_router
from app.api.health import router as health_router
from app.api.rough_work import router as rough_work_router
from app.api.sittings import router as sittings_router
from app.api.students import router as students_router
from app.core.config import get_settings
from app.services.csv_format import CSVFormatError
from app.services.image_preprocessing import ImageRejected
from app.services.privacy import require_token
from app.storage import StorageError

settings = get_settings()

# One logging setup for the whole app (uvicorn keeps its own access log). AI failures, fallbacks
# and pipeline errors are logged at WARNING; see app.ai.ledger.
logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    close_llm()  # the shared AI client's HTTP connections (see app.ai.claude.get_claude)


# Interactive docs expose the whole API surface and are not behind API_AUTH_TOKEN, so they are
# off in production (ENVIRONMENT=production) unless API_DOCS=true.
_docs = settings.api_docs_enabled
app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs" if _docs else None,
    redoc_url="/redoc" if _docs else None,
    openapi_url="/openapi.json" if _docs else None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(crud.NotFound)
async def _not_found(_: Request, exc: crud.NotFound):
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(crud.Conflict)
async def _conflict(_: Request, exc: crud.Conflict):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(IntegrityError)
async def _integrity(_: Request, exc: IntegrityError):
    # Last line of defence (e.g. two concurrent uploads racing past the app-level checks).
    return JSONResponse(status_code=409, content={"detail": "conflicts with existing data"})


@app.exception_handler(CSVFormatError)
async def _csv_error(_: Request, exc: CSVFormatError):
    return JSONResponse(status_code=422, content={"detail": exc.errors})


@app.exception_handler(ValidationError)
async def _validation(_: Request, exc: ValidationError):
    # Pydantic errors raised inside handlers (e.g. CSV rows → Assessment), not request-body errors.
    return JSONResponse(
        status_code=422, content={"detail": exc.errors(include_url=False, include_context=False)}
    )


@app.exception_handler(ImageRejected)
async def _image_rejected(_: Request, exc: ImageRejected):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.exception_handler(StorageError)
async def _storage_error(_: Request, exc: StorageError):
    return JSONResponse(status_code=503, content={"detail": f"file storage unavailable: {exc}"})


app.include_router(health_router, prefix="/api")  # always open, for uptime checks
for r in (students_router, assessments_router, sittings_router, rough_work_router, analysis_router, coaching_router,
          paper_imports_router,
          dashboard_router):
    app.include_router(r, prefix="/api", dependencies=[Depends(require_token)])


class SPAStaticFiles(StaticFiles):
    """Serves the built React app; unknown non-API paths get index.html (client-side routes)."""

    async def get_response(self, path: str, scope):
        # Starlette passes an os.path.normpath'd path: "api\\x" on Windows, "api/x" elsewhere.
        clean = path.replace("\\", "/")
        # API calls, built assets and anything that looks like a file (has an extension) are never
        # answered with the page: a missing /assets/app.js must be a 404, not HTML.
        is_api = clean.split("/", 1)[0] in ("api", "assets") or "." in clean.rsplit("/", 1)[-1]
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404 or is_api:
                raise
            return await super().get_response("index.html", scope)
        if response.status_code == 404 and not is_api:
            return await super().get_response("index.html", scope)
        return response


# Production: one origin serves both the API (/api) and the built frontend (/). In development
# Vite serves the frontend on :5173 and proxies /api here, so this mount is simply unused.
if settings.frontend_dist and (settings.frontend_dist / "index.html").is_file():
    app.mount("/", SPAStaticFiles(directory=settings.frontend_dist, html=True), name="frontend")
