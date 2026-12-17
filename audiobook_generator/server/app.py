"""Opt-in HTTP application. No server resources exist before lifespan startup."""

import hashlib
import importlib.metadata
import importlib.util
import shutil
import sqlite3
import tempfile
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, HTMLResponse, PlainTextResponse
from starlette.staticfiles import StaticFiles

from . import credentials, providers, streaming
from . import models as m
from .config import ServerConfig
from .job_manager import JobManager, book
from .job_views import quote_response
from .security import AuthManager, SecurityMiddleware, error_response
from .storage import open_verified_file, receive_upload

DEFAULT_INSPECTION = m.InspectRequest()
DEFAULT_RETRY = m.RetryJobRequest()

BODY_FIELDS = (
    m.LoginRequest.model_fields.keys()
    | m.UpdateCredentialsRequest.model_fields.keys()
    | m.CreateJobRequest.model_fields.keys()
    | m.RetryJobRequest.model_fields.keys()
)
NESTED_MODELS = {"parse": m.ParseOptions, "tts": m.TTS, "output": m.OutputOptions}


def validation_field(exc: RequestValidationError) -> str | None:
    errors = exc.errors()
    if not errors or any(error["type"] == "extra_forbidden" for error in errors):
        return None
    # Match complete locations so free-form option and credential keys stay private.
    match errors[0]["loc"]:
        case ("header", "idempotency-key"):
            return "idempotency-key"
        case ("body", name) if name in BODY_FIELDS:
            return name
        case ("body", "chapter_indices", int()):
            return "chapter_indices"
        case ("body", parent, name) if parent in NESTED_MODELS:
            if name in NESTED_MODELS[parent].model_fields:
                return name
    return None


def create_app(config: ServerConfig | None = None) -> FastAPI:
    config = config or ServerConfig()

    @asynccontextmanager
    async def lifespan(app):
        manager = await run_in_threadpool(JobManager(config).start)
        try:
            app.state.manager = manager
            app.state.auth = AuthManager(config, manager.db)
            yield
        finally:
            await run_in_threadpool(manager.close)

    app = FastAPI(
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        responses={422: {"model": m.ErrorResponse}},
    )
    cache = providers.VoiceCache(config)
    app.state.config = config
    app.add_middleware(SecurityMiddleware)

    def manager():
        return app.state.manager

    @app.exception_handler(m.Problem)
    async def problem(request, exc):
        return error_response(exc)

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return error_response(
            m.Problem(
                exc.status_code,
                {
                    404: "not_found",
                    405: "method_not_allowed",
                    413: "body_too_large",
                }.get(exc.status_code, "invalid_request"),
            )
        )

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        field = (
            validation_field(exc) if isinstance(exc, RequestValidationError) else None
        )
        return error_response(m.Problem(422, "invalid_request", field))

    @app.exception_handler(sqlite3.Error)
    @app.exception_handler(OSError)
    async def unavailable(request, exc):
        return error_response(m.Problem(503, "storage_unavailable"))

    index = config.static_dir / "index.html"

    @app.get(
        "/api/health", response_model=m.HealthResponse, response_model_exclude_none=True
    )
    def health(request: Request):
        result = dict(status="ok", ui_built=index.is_file())
        if request.state.auth["authenticated"]:
            with manager().db.read() as conn:
                counts = dict(
                    conn.execute("SELECT status,count(*) FROM jobs GROUP BY status")
                )
            try:
                version = importlib.metadata.version("epub-to-audiobook")
            except importlib.metadata.PackageNotFoundError:
                version = "source"
            result.update(
                version=version,
                ready=manager().scheduler.is_alive(),
                ffmpeg=bool(shutil.which("ffmpeg")),
                ffprobe=bool(shutil.which("ffprobe")),
                opencc=bool(importlib.util.find_spec("opencc")),
                active=counts.get("running", 0) + counts.get("cancelling", 0),
                queued=counts.get("queued", 0),
            )
        return result

    @app.get("/api/auth/status")
    def status(request: Request) -> m.AuthStatusResponse:
        return request.state.auth

    @app.post("/api/auth/login")
    def login(
        request: Request, response: Response, body: m.LoginRequest
    ) -> m.AuthStatusResponse:
        return app.state.auth.login(request, response, body.token)

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response) -> m.AuthStatusResponse:
        return app.state.auth.logout(request, response)

    @app.get("/api/settings/credentials")
    def credential_status() -> m.CredentialsStatusResponse:
        return credentials.status(config)

    @app.put("/api/settings/credentials")
    def update_credentials(
        body: m.UpdateCredentialsRequest,
    ) -> m.CredentialsStatusResponse:
        result = credentials.update(config, body.provider, body.values)
        if body.provider == "openai":
            cache.clear("openai")
        return result

    @app.delete("/api/settings/credentials/{provider_id}")
    def clear_credentials(provider_id: str) -> m.CredentialsStatusResponse:
        result = credentials.clear(config, provider_id)
        if provider_id == "openai":
            cache.clear("openai")
        return result

    @app.get("/api/providers")
    def catalog() -> m.ProviderCatalogResponse:
        return providers.catalog(config)

    @app.get("/api/providers/{provider_id}/choices/{source}")
    def choices(request: Request, provider_id: str, source: str) -> m.ChoicesResponse:
        return providers.choices(
            config, provider_id, source, dict(request.query_params), cache
        )

    @app.get("/api/providers/{provider_id}/voices")
    def voices(request: Request, provider_id: str) -> m.ChoicesResponse:
        return choices(request, provider_id, "voices")

    @app.get("/api/books")
    def books(
        limit: int = Query(30, ge=1, le=100),
        offset: int = Query(0, ge=0, le=1000000),
    ) -> list[m.BookSummary]:
        return manager().recent_books(limit, offset)

    @app.post(
        "/api/books",
        status_code=201,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "multipart/form-data": {
                        "schema": {
                            "type": "object",
                            "properties": {
                                "file": {"type": "string", "format": "binary"}
                            },
                        }
                    }
                },
            }
        },
    )
    async def upload(request: Request) -> m.BookUploadResponse:
        if not manager().upload_slots.acquire(False):
            raise m.Problem(429, "upload_busy")
        try:
            with tempfile.TemporaryDirectory(dir=config.data_dir / "staging") as temp:
                stage = Path(temp) / "book"
                stage.mkdir(mode=0o700)
                size, sha = await receive_upload(
                    request, stage / "source.epub", config.max_upload_mb << 20
                )
                return await run_in_threadpool(manager().register, stage, size, sha)
        finally:
            manager().upload_slots.release()

    @app.post("/api/books/{book_id}/inspect")
    def inspect(
        book_id: str, body: m.InspectRequest = DEFAULT_INSPECTION
    ) -> m.InspectionResponse:
        return manager().plan(
            m.CreateJobRequest(book_id=book_id, **body.model_dump()), inspect=True
        )

    @app.post("/api/books/{book_id}/quote")
    def quote(book_id: str, body: m.QuoteRequest) -> m.QuoteResponse:
        req = m.CreateJobRequest(book_id=book_id, **body.model_dump())
        return quote_response(manager().plan(req)["plan"])

    @app.get("/api/books/{book_id}/cover")
    def cover(request: Request, book_id: str):
        with manager().db.read() as conn:
            book(conn, book_id)
        root = config.data_dir / "books" / book_id
        if not (root / "cover.jpg").is_file():
            raise m.Problem(404, "no_cover")
        stack = ExitStack()
        try:
            file = stack.enter_context(open_verified_file(root, "cover.jpg"))
            digest = hashlib.file_digest(file, "sha256").hexdigest()
            return streaming.serve_file(
                request, file, "image/jpeg", "cover.jpg", digest, stack
            )
        except BaseException:
            stack.close()
            raise

    @app.post("/api/jobs", status_code=202)
    def create_job(
        response: Response, body: m.CreateJobRequest, idempotency_key: str = Header()
    ) -> m.JobSummary:
        result = manager().create_job(body, idempotency_key)
        response.headers["Location"] = result["detail_url"]
        return result

    @app.post("/api/jobs/lookup")
    def lookup_job(
        body: m.JobLookupRequest, idempotency_key: str = Header()
    ) -> m.JobLookupResponse:
        return m.JobLookupResponse(
            job_id=manager().lookup_job(idempotency_key, body.parent_job_id)
        )

    @app.get("/api/jobs")
    def jobs(
        status: m.Status | None = None,
        limit: int = Query(50, ge=1, le=100),
        offset: int = Query(0, ge=0, le=1000000),
    ) -> list[m.JobSummary]:
        return manager().list_jobs(status, limit, offset)

    @app.get("/api/jobs/{job_id}/logs")
    def logs(job_id: str, download: bool = False):
        content = manager().log_text(job_id)
        headers = {"Cache-Control": "no-store"}
        if download:
            headers["Content-Disposition"] = f'attachment; filename="{job_id}.log"'
        return PlainTextResponse(content, headers=headers)

    @app.get("/api/jobs/{job_id}")
    def detail(job_id: str) -> m.JobDetail:
        return manager().detail(job_id)

    @app.get("/api/jobs/{job_id}/events")
    async def events(request: Request, job_id: str):
        return await streaming.event_stream(request, manager(), job_id)

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel(job_id: str) -> m.JobSummary:
        return manager().cancel_job(job_id)

    @app.post("/api/jobs/{job_id}/retry/quote")
    def retry_quote(
        job_id: str, body: m.RetryJobRequest = DEFAULT_RETRY
    ) -> m.QuoteResponse:
        req, parent = manager().retry_request(job_id, body)
        return quote_response(manager().plan(req, parent)["plan"])

    @app.post("/api/jobs/{job_id}/retry", status_code=202)
    def retry(
        response: Response,
        job_id: str,
        body: m.RetryJobRequest = DEFAULT_RETRY,
        idempotency_key: str = Header(),
    ) -> m.JobSummary:
        result = manager().retry_job(job_id, body, idempotency_key)
        response.headers["Location"] = result["detail_url"]
        return result

    @app.delete("/api/jobs/{job_id}", status_code=204)
    def delete(job_id: str, delete_files: bool = False):
        manager().delete_job(job_id, delete_files)
        return Response(status_code=204)

    @app.get("/api/jobs/{job_id}/artifacts")
    def artifacts(job_id: str) -> list[m.ArtifactInfo]:
        return manager().detail(job_id)["artifacts"]

    @app.head(
        "/api/jobs/{job_id}/artifacts/{artifact_id}", operation_id="head_artifact"
    )
    @app.get("/api/jobs/{job_id}/artifacts/{artifact_id}")
    def artifact(
        request: Request, job_id: str, artifact_id: str, download: bool = False
    ):
        return streaming.download_artifact(
            manager(), request, job_id, artifact_id, download
        )

    @app.get("/api/jobs/{job_id}/archive.zip")
    def archive(job_id: str):
        return streaming.archive(manager(), job_id)

    if (config.static_dir / "assets").is_dir():
        app.mount(
            "/assets",
            StaticFiles(directory=config.static_dir / "assets"),
            name="assets",
        )

    @app.get("/")
    @app.get("/jobs")
    @app.get("/jobs/{job_id}")
    @app.get("/books/{book_id}")
    def shell():
        if index.is_file():
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return HTMLResponse(
            "<!doctype html><title>EPUB to Audiobook</title><h1>UI not built</h1><p>Run npm ci and npm run build in frontend/ or install a release with UI assets.</p>"
        )

    return app
