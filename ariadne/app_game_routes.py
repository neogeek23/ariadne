from __future__ import annotations

from datetime import datetime, timezone
import secrets
from typing import Any, Callable

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from .auth.keycloak import AuthContext
from .db.storage import TaskRunRecord
from .utils.errors import safe_error_detail


def _game_from_payload(payload: dict[str, Any]) -> str:
    game = payload.get("game") if isinstance(payload, dict) else None
    return str(game).strip() if isinstance(game, str) and game.strip() else "wolf"


def _record_simple_task(module: Any, task_name: str, started: datetime, status: str, detail: str | None = None) -> None:
    finished = datetime.now(timezone.utc)
    duration_sec = (finished - started).total_seconds()
    module.record_task_run(task_name, status, duration_sec)
    try:
        module.storage.record_task_run(
            TaskRunRecord(
                request_code=None,
                task=task_name,
                status=status,
                detail=detail,
                started_at=started,
                finished_at=finished,
                duration_ms=int(duration_sec * 1000),
            )
        )
    except Exception:
        pass


def _require_game_mode_hook(module: Any, request: Request) -> None:
    expected = module.settings.game_mode_hook_token
    if not expected:
        raise HTTPException(status_code=503, detail="game mode hook token not configured")
    token = request.headers.get("x-ariadne-game-mode-token", "")
    if not token and request.headers.get("authorization", "").lower().startswith("bearer "):
        token = request.headers.get("authorization", "")[7:].strip()
    if not secrets.compare_digest(token, expected):
        raise HTTPException(status_code=401, detail="invalid game mode hook token")


async def _run_game_mode_action(module: Any, action: str, payload: dict[str, Any], actor: str) -> JSONResponse:
    started = datetime.now(timezone.utc)
    status = "ok"
    error_detail = ""
    game = _game_from_payload(payload)
    note = module._note_from_payload(payload)
    task_name = f"game_mode_{action}"
    try:
        if action == "start":
            result = module.game_mode.start(game, note=note)
        elif action == "stop":
            result = module.game_mode.stop(game, note=note)
        else:
            raise HTTPException(status_code=400, detail="invalid action")
        module._record_event(task_name, {"actor": actor, "status": "ok", "game": game, "note": note or "", "result": result})
        return JSONResponse(result)
    except HTTPException:
        status = "error"
        raise
    except Exception as exc:
        status = "error"
        error_detail = safe_error_detail(exc, f"game mode {action} failed")
        module._record_event(task_name, {"actor": actor, "status": "error", "game": game, "error": error_detail})
        raise HTTPException(status_code=502, detail=error_detail)
    finally:
        _record_simple_task(module, task_name, started, status, error_detail or None)


def _ensure_wolf_oauth2(module: Any, ctx: AuthContext) -> JSONResponse:
    module._require_admin(ctx)
    started = datetime.now(timezone.utc)
    status = "ok"
    detail = ""
    try:
        result = module.oauth2_proxy.ensure_wolf()
        if result.get("status") != "ok":
            status = "error"
            detail = str(result.get("detail") or "wolf oauth2 ensure failed")
            raise HTTPException(status_code=502, detail=detail)
        module._record_event("wolf_oidc_ensure", {"actor": ctx.username or "admin", **result})
        return JSONResponse(result)
    except HTTPException:
        raise
    except Exception as exc:
        status = "error"
        detail = safe_error_detail(exc, "wolf oauth2 ensure failed")
        module._record_event("wolf_oidc_ensure", {"actor": ctx.username or "admin", "status": "error", "detail": detail})
        raise HTTPException(status_code=502, detail=detail)
    finally:
        _record_simple_task(module, "wolf_oidc_ensure", started, status, detail or None)


def _register_game_routes(app: FastAPI, require_auth: Callable, deps: Callable[[], Any]) -> None:
    @app.get("/api/game-stream/me")
    def get_game_stream_profile(ctx: AuthContext = Depends(require_auth)) -> JSONResponse:
        """Return the Wolf profile policy for the authenticated Keycloak user."""

        module = deps()
        return JSONResponse(module.game_stream_profiles.profile_for(ctx.username or "", ctx.groups))

    @app.get("/api/admin/game-mode/status")
    def get_game_mode_status(ctx: AuthContext = Depends(require_auth)) -> JSONResponse:
        """Return the current game-mode state for authenticated administrators."""

        module = deps()
        module._require_admin(ctx)
        try:
            return JSONResponse(module.game_mode.status())
        except Exception:
            raise HTTPException(status_code=502, detail="failed to load game mode status")

    @app.post("/api/admin/game-mode/start")
    async def start_game_mode(request: Request, ctx: AuthContext = Depends(require_auth)) -> JSONResponse:
        """Scale infrastructure GPU workloads down for an administrator-triggered game session."""

        module = deps()
        module._require_admin(ctx)
        payload = await module._read_json_payload(request)
        return await _run_game_mode_action(module, "start", payload, ctx.username or "admin")

    @app.post("/api/admin/game-mode/stop")
    async def stop_game_mode(request: Request, ctx: AuthContext = Depends(require_auth)) -> JSONResponse:
        """Restore infrastructure GPU workloads after an administrator-triggered game session."""

        module = deps()
        module._require_admin(ctx)
        payload = await module._read_json_payload(request)
        return await _run_game_mode_action(module, "stop", payload, ctx.username or "admin")

    @app.post("/api/game-mode/start")
    async def start_game_mode_hook(request: Request) -> JSONResponse:
        """Scale infrastructure GPU workloads down for a trusted game-stream hook."""

        module = deps()
        _require_game_mode_hook(module, request)
        payload = await module._read_json_payload(request)
        return await _run_game_mode_action(module, "start", payload, "game-stream-hook")

    @app.post("/api/game-mode/stop")
    async def stop_game_mode_hook(request: Request) -> JSONResponse:
        """Restore infrastructure GPU workloads for a trusted game-stream hook."""

        module = deps()
        _require_game_mode_hook(module, request)
        payload = await module._read_json_payload(request)
        return await _run_game_mode_action(module, "stop", payload, "game-stream-hook")

    @app.post("/api/admin/game-stream/wolf/oauth2/ensure")
    def ensure_wolf_oauth2(ctx: AuthContext = Depends(require_auth)) -> JSONResponse:
        """Ensure Keycloak and Vault state for the Wolf oauth2-proxy."""

        return _ensure_wolf_oauth2(deps(), ctx)

    @app.post("/api/admin/game-stream/sunshine/oauth2/ensure")
    def ensure_sunshine_oauth2_alias(ctx: AuthContext = Depends(require_auth)) -> JSONResponse:
        """Keep the old Sunshine route as a transition alias for Wolf."""

        return _ensure_wolf_oauth2(deps(), ctx)
