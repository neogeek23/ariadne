from __future__ import annotations

from datetime import datetime, timezone
import threading
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from .auth.keycloak import AuthContext, authenticator
from .db.database import Database
from .db.storage import Storage
from .manager.provisioning import ProvisioningManager
from .scheduler.cron import CronScheduler
from .services.comms import comms
from .services.firefly import firefly
from .services.keycloak_admin import keycloak_admin
from .services.mailu import mailu
from .services.nextcloud import nextcloud
from .services.vaultwarden_sync import run_vaultwarden_sync
from .services.vault import vault
from .services.wger import wger
from .settings import settings
from .utils.errors import safe_error_detail
from .utils.http import extract_bearer_token
from .utils.logging import LogConfig, configure_logging, get_logger
from .utils.passwords import random_password


configure_logging(LogConfig(level=settings.log_level))
logger = get_logger(__name__)

db = Database(settings.portal_database_url)
storage = Storage(db)
provisioning = ProvisioningManager(db, storage)
scheduler = CronScheduler(storage, settings.schedule_tick_sec)


app = FastAPI(title=settings.app_name)


def _require_auth(request: Request) -> AuthContext:
    token = extract_bearer_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="missing bearer token")
    try:
        return authenticator.authenticate(token)
    except Exception:
        raise HTTPException(status_code=401, detail="invalid token")


def _require_admin(ctx: AuthContext) -> None:
    if ctx.username and ctx.username in settings.portal_admin_users:
        return
    if settings.portal_admin_groups and set(ctx.groups).intersection(settings.portal_admin_groups):
        return
    raise HTTPException(status_code=403, detail="forbidden")


def _require_account_access(ctx: AuthContext) -> None:
    if not settings.account_allowed_groups:
        return
    if set(ctx.groups).intersection(settings.account_allowed_groups):
        return
    raise HTTPException(status_code=403, detail="forbidden")


@app.on_event("startup")
def _startup() -> None:
    db.ensure_schema()
    provisioning.start()

    scheduler.add_task("schedule.mailu_sync", settings.mailu_sync_cron, lambda: mailu.sync("ariadne_schedule"))
    scheduler.add_task(
        "schedule.nextcloud_sync",
        settings.nextcloud_sync_cron,
        lambda: nextcloud.sync_mail(wait=False),
    )
    scheduler.add_task("schedule.vaultwarden_sync", settings.vaultwarden_sync_cron, run_vaultwarden_sync)
    scheduler.add_task("schedule.wger_admin", settings.wger_admin_cron, lambda: wger.ensure_admin(wait=False))
    scheduler.add_task(
        "schedule.vault_k8s_auth",
        settings.vault_k8s_auth_cron,
        lambda: vault.sync_k8s_auth(wait=True),
    )
    scheduler.add_task(
        "schedule.vault_oidc",
        settings.vault_oidc_cron,
        lambda: vault.sync_oidc(wait=True),
    )
    scheduler.add_task(
        "schedule.comms_guest_name",
        settings.comms_guest_name_cron,
        lambda: comms.run_guest_name_randomizer(wait=True),
    )
    scheduler.add_task(
        "schedule.comms_pin_invite",
        settings.comms_pin_invite_cron,
        lambda: comms.run_pin_invite(wait=True),
    )
    scheduler.add_task(
        "schedule.comms_reset_room",
        settings.comms_reset_room_cron,
        lambda: comms.run_reset_room(wait=True),
    )
    scheduler.add_task(
        "schedule.comms_seed_room",
        settings.comms_seed_room_cron,
        lambda: comms.run_seed_room(wait=True),
    )
    scheduler.start()
    logger.info(
        "ariadne started",
        extra={
            "event": "startup",
            "mailu_cron": settings.mailu_sync_cron,
            "nextcloud_cron": settings.nextcloud_sync_cron,
            "vaultwarden_cron": settings.vaultwarden_sync_cron,
            "wger_admin_cron": settings.wger_admin_cron,
            "vault_k8s_auth_cron": settings.vault_k8s_auth_cron,
            "vault_oidc_cron": settings.vault_oidc_cron,
            "comms_guest_name_cron": settings.comms_guest_name_cron,
            "comms_pin_invite_cron": settings.comms_pin_invite_cron,
            "comms_reset_room_cron": settings.comms_reset_room_cron,
            "comms_seed_room_cron": settings.comms_seed_room_cron,
        },
    )


@app.on_event("shutdown")
def _shutdown() -> None:
    scheduler.stop()
    provisioning.stop()
    db.close()
    logger.info("ariadne stopped", extra={"event": "shutdown"})


@app.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True}


@app.get(settings.metrics_path)
def metrics() -> Response:
    payload = generate_latest()
    return Response(payload, media_type=CONTENT_TYPE_LATEST)


@app.get("/api/admin/access/requests")
def list_access_requests(ctx: AuthContext = Depends(_require_auth)) -> JSONResponse:
    _require_admin(ctx)
    logger.info(
        "list access requests",
        extra={"event": "access_requests_list", "actor": ctx.username or ""},
    )
    try:
        rows = storage.list_pending_requests()
    except Exception:
        raise HTTPException(status_code=502, detail="failed to load requests")

    output: list[dict[str, Any]] = []
    for row in rows:
        created_at = row.get("created_at")
        output.append(
            {
                "id": row.get("request_code"),
                "username": row.get("username"),
                "email": row.get("contact_email") or "",
                "request_code": row.get("request_code"),
                "created_at": created_at.isoformat() if isinstance(created_at, datetime) else "",
                "note": row.get("note") or "",
            }
        )
    return JSONResponse({"requests": output})


@app.post("/api/admin/access/requests/{username}/approve")
async def approve_access_request(
    username: str,
    request: Request,
    ctx: AuthContext = Depends(_require_auth),
) -> JSONResponse:
    _require_admin(ctx)
    try:
        payload = await request.json()
    except Exception:
        payload = {}

    flags_raw = payload.get("flags") if isinstance(payload, dict) else None
    flags = [f for f in flags_raw if isinstance(f, str)] if isinstance(flags_raw, list) else []
    flags = [f for f in flags if f in settings.allowed_flag_groups]
    note = payload.get("note") if isinstance(payload, dict) else None
    note = str(note).strip() if isinstance(note, str) else None

    decided_by = ctx.username or ""
    try:
        row = db.fetchone(
            """
            UPDATE access_requests
            SET status = 'approved',
                decided_at = NOW(),
                decided_by = %s,
                approval_flags = %s,
                approval_note = %s
            WHERE username = %s
              AND status = 'pending'
              AND email_verified_at IS NOT NULL
            RETURNING request_code
            """,
            (decided_by or None, flags or None, note, username),
        )
    except Exception:
        raise HTTPException(status_code=502, detail="failed to approve request")

    if not row:
        logger.info(
            "access request approval ignored",
            extra={"event": "access_request_approve", "actor": decided_by, "username": username, "status": "skipped"},
        )
        return JSONResponse({"ok": True, "request_code": ""})

    request_code = row.get("request_code") or ""
    if request_code:
        threading.Thread(
            target=provisioning.provision_access_request,
            args=(request_code,),
            daemon=True,
        ).start()
    logger.info(
        "access request approved",
        extra={
            "event": "access_request_approve",
            "actor": decided_by,
            "username": username,
            "request_code": request_code,
        },
    )
    return JSONResponse({"ok": True, "request_code": request_code})


@app.post("/api/admin/access/requests/{username}/deny")
async def deny_access_request(
    username: str,
    request: Request,
    ctx: AuthContext = Depends(_require_auth),
) -> JSONResponse:
    _require_admin(ctx)
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    note = payload.get("note") if isinstance(payload, dict) else None
    note = str(note).strip() if isinstance(note, str) else None
    decided_by = ctx.username or ""

    try:
        row = db.fetchone(
            """
            UPDATE access_requests
            SET status = 'denied',
                decided_at = NOW(),
                decided_by = %s,
                denial_note = %s
            WHERE username = %s AND status = 'pending'
            RETURNING request_code
            """,
            (decided_by or None, note, username),
        )
    except Exception:
        raise HTTPException(status_code=502, detail="failed to deny request")

    if not row:
        logger.info(
            "access request denial ignored",
            extra={"event": "access_request_deny", "actor": decided_by, "username": username, "status": "skipped"},
        )
        return JSONResponse({"ok": True, "request_code": ""})
    logger.info(
        "access request denied",
        extra={
            "event": "access_request_deny",
            "actor": decided_by,
            "username": username,
            "request_code": row.get("request_code") or "",
        },
    )
    return JSONResponse({"ok": True, "request_code": row.get("request_code")})


@app.post("/api/account/mailu/rotate")
def rotate_mailu_password(ctx: AuthContext = Depends(_require_auth)) -> JSONResponse:
    _require_account_access(ctx)
    if not keycloak_admin.ready():
        raise HTTPException(status_code=503, detail="server not configured")

    username = ctx.username or ""
    if not username:
        raise HTTPException(status_code=400, detail="missing username")

    logger.info(
        "mailu password rotate requested",
        extra={"event": "mailu_rotate", "username": username},
    )
    password = random_password()
    try:
        keycloak_admin.set_user_attribute(username, "mailu_app_password", password)
    except Exception:
        raise HTTPException(status_code=502, detail="failed to update mail password")

    sync_enabled = bool(settings.mailu_sync_url)
    sync_ok = False
    sync_error = ""
    if sync_enabled:
        try:
            mailu.sync("ariadne_mailu_rotate")
            sync_ok = True
        except Exception as exc:
            sync_error = safe_error_detail(exc, "sync request failed")

    nextcloud_sync: dict[str, Any] = {"status": "skipped"}
    try:
        nextcloud_sync = nextcloud.sync_mail(username, wait=True)
    except Exception as exc:
        nextcloud_sync = {"status": "error", "detail": safe_error_detail(exc, "failed to sync nextcloud")}

    logger.info(
        "mailu password rotate completed",
        extra={
            "event": "mailu_rotate",
            "username": username,
            "sync_enabled": sync_enabled,
            "sync_ok": sync_ok,
            "nextcloud_status": nextcloud_sync.get("status") if isinstance(nextcloud_sync, dict) else "",
        },
    )
    return JSONResponse(
        {
            "password": password,
            "sync_enabled": sync_enabled,
            "sync_ok": sync_ok,
            "sync_error": sync_error,
            "nextcloud_sync": nextcloud_sync,
        }
    )


@app.post("/api/account/wger/reset")
def reset_wger_password(ctx: AuthContext = Depends(_require_auth)) -> JSONResponse:
    _require_account_access(ctx)
    if not keycloak_admin.ready():
        raise HTTPException(status_code=503, detail="server not configured")

    username = ctx.username or ""
    if not username:
        raise HTTPException(status_code=400, detail="missing username")

    mailu_email = f"{username}@{settings.mailu_domain}"
    try:
        user = keycloak_admin.find_user(username) or {}
        attrs = user.get("attributes") if isinstance(user, dict) else None
        if isinstance(attrs, dict):
            raw_mailu = attrs.get("mailu_email")
            if isinstance(raw_mailu, list) and raw_mailu:
                mailu_email = str(raw_mailu[0])
            elif isinstance(raw_mailu, str) and raw_mailu:
                mailu_email = raw_mailu
    except Exception:
        pass

    logger.info("wger password reset requested", extra={"event": "wger_reset", "username": username})
    password = random_password()
    try:
        result = wger.sync_user(username, mailu_email, password, wait=True)
        status_val = result.get("status") if isinstance(result, dict) else "error"
        if status_val != "ok":
            raise RuntimeError(f"wger sync {status_val}")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=safe_error_detail(exc, "wger sync failed"))

    try:
        keycloak_admin.set_user_attribute(username, "wger_password", password)
        keycloak_admin.set_user_attribute(
            username,
            "wger_password_updated_at",
            datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
    except Exception:
        raise HTTPException(status_code=502, detail="failed to store wger password")

    logger.info("wger password reset completed", extra={"event": "wger_reset", "username": username})
    return JSONResponse({"status": "ok", "password": password})


@app.post("/api/account/firefly/reset")
def reset_firefly_password(ctx: AuthContext = Depends(_require_auth)) -> JSONResponse:
    _require_account_access(ctx)
    if not keycloak_admin.ready():
        raise HTTPException(status_code=503, detail="server not configured")

    username = ctx.username or ""
    if not username:
        raise HTTPException(status_code=400, detail="missing username")

    mailu_email = f"{username}@{settings.mailu_domain}"
    try:
        user = keycloak_admin.find_user(username) or {}
        attrs = user.get("attributes") if isinstance(user, dict) else None
        if isinstance(attrs, dict):
            raw_mailu = attrs.get("mailu_email")
            if isinstance(raw_mailu, list) and raw_mailu:
                mailu_email = str(raw_mailu[0])
            elif isinstance(raw_mailu, str) and raw_mailu:
                mailu_email = raw_mailu
    except Exception:
        pass

    logger.info("firefly password reset requested", extra={"event": "firefly_reset", "username": username})
    password = random_password(24)
    try:
        result = firefly.sync_user(mailu_email, password, wait=True)
        status_val = result.get("status") if isinstance(result, dict) else "error"
        if status_val != "ok":
            raise RuntimeError(f"firefly sync {status_val}")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=safe_error_detail(exc, "firefly sync failed"))

    try:
        keycloak_admin.set_user_attribute(username, "firefly_password", password)
        keycloak_admin.set_user_attribute(
            username,
            "firefly_password_updated_at",
            datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
    except Exception:
        raise HTTPException(status_code=502, detail="failed to store firefly password")

    logger.info("firefly password reset completed", extra={"event": "firefly_reset", "username": username})
    return JSONResponse({"status": "ok", "password": password})


@app.post("/api/account/nextcloud/mail/sync")
async def nextcloud_mail_sync(request: Request, ctx: AuthContext = Depends(_require_auth)) -> JSONResponse:
    _require_account_access(ctx)
    if not keycloak_admin.ready():
        raise HTTPException(status_code=503, detail="server not configured")

    username = ctx.username or ""
    if not username:
        raise HTTPException(status_code=400, detail="missing username")

    try:
        payload = await request.json()
    except Exception:
        payload = {}
    wait = bool(payload.get("wait", True)) if isinstance(payload, dict) else True

    logger.info(
        "nextcloud mail sync requested",
        extra={"event": "nextcloud_sync", "username": username, "wait": wait},
    )
    try:
        result = nextcloud.sync_mail(username, wait=wait)
        logger.info(
            "nextcloud mail sync completed",
            extra={
                "event": "nextcloud_sync",
                "username": username,
                "status": result.get("status") if isinstance(result, dict) else "",
            },
        )
        return JSONResponse(result)
    except Exception as exc:
        logger.info(
            "nextcloud mail sync failed",
            extra={"event": "nextcloud_sync", "username": username, "error": safe_error_detail(exc, "failed")},
        )
        raise HTTPException(status_code=502, detail=safe_error_detail(exc, "failed to sync nextcloud mail"))
