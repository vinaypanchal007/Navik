import re
from typing import Annotated
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from app.core.auth_dependencies import AuthenticatedUser, get_current_user
from app.execution.preview_service import PREVIEW_COOKIE_SECONDS, PreviewService

router = APIRouter(prefix="/projects/{project_id}/preview", tags=["previews"])
CurrentUser = Annotated[AuthenticatedUser, Depends(get_current_user)]
_ORIGIN_SUFFIX = ".preview.localhost"
_COOKIE_NAME = "devpilot_preview"
_ISOLATED_PATH = re.compile(r"/api/projects/[0-9a-f]{24}/preview/(?:handoff/([0-9a-f]{32})|content/([0-9a-f]{32})/.*)")
_PRIVATE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


async def restrict_preview_origin(request: Request, call_next):
    hostname = (request.url.hostname or "").rstrip(".")
    if hostname == _ORIGIN_SUFFIX[1:] or hostname.endswith(_ORIGIN_SUFFIX):
        allowed = _ISOLATED_PATH.fullmatch(request.url.path)
        if not allowed or hostname != (allowed.group(1) or allowed.group(2)) + _ORIGIN_SUFFIX:
            return JSONResponse({"detail": "Not found."}, status_code=404, headers=_PRIVATE_HEADERS)
    return await call_next(request)


def require_preview_origin(request, preview_id):
    if request.url.hostname != preview_id + _ORIGIN_SUFFIX:
        raise HTTPException(404, "Preview content uses its isolated origin.")


class PreviewStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    arguments: list[Annotated[str, Field(max_length=2048, pattern=r"^[^\x00]*$")]] = Field(
        min_length=1, max_length=64,
    )
    port: int = Field(ge=1024, le=65535)


def website_entry(entry: str | None) -> str:
    if entry is None:
        return ""
    if (
        len(entry) > 512 or not entry.lower().endswith((".html", ".htm"))
        or any(part in {"", ".", ".."} for part in entry.split("/"))
        or any(ord(char) < 32 or char in "\\:%" for char in entry)
    ):
        raise HTTPException(422, "Choose a workspace-relative HTML file.")
    return quote(entry, safe="/")


def get_service(request: Request) -> PreviewService:
    service = getattr(request.app.state, "preview_service", None)
    if service is None:
        raise HTTPException(503, "Preview service is unavailable.")
    return service


Service = Annotated[PreviewService, Depends(get_service)]


@router.post("", status_code=202)
async def start_preview(project_id: str, payload: PreviewStart, current: CurrentUser, service: Service):
    return await service.start(current.id, project_id, payload.arguments, payload.port)


@router.get("")
async def preview_status(project_id: str, current: CurrentUser, service: Service):
    return await service.status(current.id, project_id)


@router.delete("")
async def stop_preview(project_id: str, current: CurrentUser, service: Service):
    return await service.stop(current.id, project_id)


@router.get("/open/{preview_id}")
async def open_preview(project_id: str, preview_id: str, current: CurrentUser, service: Service, entry: str | None = None):
    website_entry(entry)
    ticket = await service.issue_ticket(current, project_id, preview_id)
    origin = f"http://{preview_id}{_ORIGIN_SUFFIX}:{service.settings.port}"
    query = urlencode({"ticket": ticket, **({"entry": entry} if entry is not None else {})})
    return RedirectResponse(
        f"{origin}/api/projects/{project_id}/preview/handoff/{preview_id}?{query}",
        status_code=303, headers=_PRIVATE_HEADERS,
    )


@router.get("/handoff/{preview_id}")
async def preview_handoff(
    project_id: str, preview_id: str, ticket: str, request: Request, service: Service, entry: str | None = None,
):
    require_preview_origin(request, preview_id)
    target = website_entry(entry)
    grant = await service.redeem_ticket(project_id, preview_id, ticket)
    path = f"/api/projects/{project_id}/preview/content/{preview_id}/"
    response = RedirectResponse(path + target, status_code=303, headers=_PRIVATE_HEADERS)
    response.set_cookie(_COOKIE_NAME, grant, path=path, max_age=PREVIEW_COOKIE_SECONDS,
                        httponly=True, samesite="lax", secure=request.url.scheme == "https")
    return response


@router.api_route("/content/{preview_id}/{path:path}", methods=["GET", "HEAD"])
async def preview_content(
    project_id: str, preview_id: str, path: str, request: Request, service: Service,
):
    require_preview_origin(request, preview_id)
    user_id = await service.authorize_browser(project_id, preview_id, request.cookies.get(_COOKIE_NAME))
    query = quote(request.url.query, safe="!$&'()*+,;=:@/?%[]")
    target = "/" + quote(path, safe="/")
    if query:
        target += "?" + query
    if len(target) > 8192:
        raise HTTPException(414, "Preview URL is too long.")
    status, content_type, body = await service.fetch(user_id, project_id, preview_id, target, request.method)
    if not 200 <= status <= 599 or 300 <= status < 400:
        raise HTTPException(502, "Preview server returned an unsupported response or redirect.")
    mime = content_type.partition(";")[0].strip().lower()
    if 200 <= status < 300 and path.lower().endswith((".js", ".mjs")):
        mime = "text/javascript"
    if not re.fullmatch(r"[a-z0-9.+-]+/[a-z0-9.+-]+", mime):
        mime = "application/octet-stream"
    policy = (
        "sandbox allow-scripts allow-same-origin; default-src 'none'; base-uri 'none'; form-action 'none'; "
        "script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; font-src 'self'; media-src 'self'; connect-src 'self'; frame-ancestors 'none'"
    )
    return Response(body, status_code=status, media_type=mime, headers={
        **_PRIVATE_HEADERS,
        "Content-Security-Policy": policy,
        "Cross-Origin-Resource-Policy": "same-origin",
        "X-Content-Type-Options": "nosniff",
    })
