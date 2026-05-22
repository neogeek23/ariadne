from __future__ import annotations

from datetime import datetime, timezone
from html import escape
import ipaddress
import secrets
from typing import Any, Callable

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .auth.keycloak import AuthContext
from .db.storage import TaskRunRecord
from .metrics.metrics import (
    record_game_stream_firewall_unlock,
    record_game_stream_pairing_attempt,
    set_game_stream_firewall_active_unlocks,
)
from .utils.errors import safe_error_detail


def _game_from_payload(payload: dict[str, Any]) -> str:
    game = payload.get("game") if isinstance(payload, dict) else None
    return str(game).strip() if isinstance(game, str) and game.strip() else "wolf"


def _clean_ip(value: Any) -> str:
    text = str(value or "").split(",", 1)[0].strip()
    if not text:
        raise HTTPException(status_code=400, detail="missing ip")
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid ip")


def _source_ip(request: Request) -> str:
    for header in ("x-portal-client-ip", "x-forwarded-for", "x-real-ip"):
        value = request.headers.get(header)
        if value:
            return _clean_ip(value)
    return _clean_ip(request.client.host if request.client else "")


def _is_game_stream_admin(module: Any, ctx: AuthContext) -> bool:
    groups = {group.strip().lstrip("/") for group in ctx.groups if isinstance(group, str)}
    admin_group = str(module.settings.game_stream_admin_group or "").strip().lstrip("/")
    return bool((ctx.username and ctx.username in module.settings.portal_admin_users) or (admin_group and admin_group in groups))


def _require_game_stream_access(module: Any, ctx: AuthContext) -> dict[str, Any]:
    profile = module.game_stream_profiles.profile_for(ctx.username or "", ctx.groups)
    if not profile.get("allowed") and _is_game_stream_admin(module, ctx):
        profile = {**profile, "allowed": True}
    if not profile.get("allowed"):
        raise HTTPException(status_code=403, detail="forbidden")
    return profile


def _safe_wolf_call(fn: Callable[[], dict[str, Any]], fallback_key: str) -> dict[str, Any]:
    try:
        return fn()
    except Exception as exc:
        return {"success": False, fallback_key: [], "error": safe_error_detail(exc, "wolf api unavailable")}


def _as_list(payload: dict[str, Any], keys: tuple[str, ...]) -> list[dict[str, Any]]:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def _client_name(client: dict[str, Any], fallback: str) -> str:
    for key in ("name", "hostname", "app_state_folder", "client_name", "device_name"):
        value = client.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    client_id = str(client.get("client_id") or client.get("uuid") or fallback)
    return f"paired-{client_id[-6:]}" if client_id else fallback


def _summarize_clients(payload: dict[str, Any]) -> list[dict[str, Any]]:
    clients = _as_list(payload, ("clients", "data"))
    summary: list[dict[str, Any]] = []
    for idx, client in enumerate(clients, start=1):
        client_id = str(client.get("client_id") or client.get("uuid") or client.get("id") or "")
        summary.append({"id": client_id, "name": _client_name(client, f"paired-{idx}"), "raw": client})
    return summary


def _pending_secret(request_item: dict[str, Any]) -> str:
    for key in ("pair_secret", "pairSecret", "secret", "id"):
        value = request_item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _pending_ip(request_item: dict[str, Any]) -> str:
    for key in ("client_ip", "clientIp", "ip", "address", "remote_address"):
        value = request_item.get(key)
        if isinstance(value, str) and value.strip():
            return value.split(":", 1)[0].strip()
    return ""


def _summarize_pending(payload: dict[str, Any], source_ip: str | None = None, include_secrets: bool = True) -> list[dict[str, Any]]:
    requests = _as_list(payload, ("requests", "pending", "data"))
    summary: list[dict[str, Any]] = []
    for idx, request_item in enumerate(requests, start=1):
        client_ip = _pending_ip(request_item)
        if source_ip and client_ip and client_ip != source_ip:
            continue
        pair_secret = _pending_secret(request_item)
        item = {
            "name": _client_name(request_item, f"pending-{idx}"),
            "client_ip": client_ip,
            "raw": request_item,
        }
        if include_secrets:
            item["pair_secret"] = pair_secret
        summary.append(item)
    return summary


def _gpu_priority(game_mode: dict[str, Any]) -> str:
    if game_mode.get("active"):
        return "wolf"
    workloads = game_mode.get("workloads") if isinstance(game_mode.get("workloads"), list) else []
    effective = [
        item.get("effective_replicas")
        for item in workloads
        if isinstance(item, dict) and isinstance(item.get("effective_replicas"), int)
    ]
    if not effective:
        return "unknown"
    if any(value == 0 for value in effective) and any(value > 0 for value in effective):
        return "mixed"
    return "ai"


def _clean_query_source_ip(request: Request) -> str | None:
    source_ip = request.query_params.get("source_ip")
    return _clean_ip(source_ip) if source_ip else None


def _bounded_firewall_ttl(module: Any, payload: dict[str, Any]) -> int:
    try:
        ttl_seconds = int(payload.get("ttl_seconds") or module.settings.game_stream_firewall_unlock_ttl_sec)
    except (TypeError, ValueError):
        ttl_seconds = module.settings.game_stream_firewall_unlock_ttl_sec
    return max(60, min(ttl_seconds, module.settings.game_stream_firewall_unlock_ttl_sec))


def _require_gatekeeper(module: Any) -> None:
    if not module.wolf_gatekeeper.enabled():
        raise HTTPException(status_code=503, detail="wolf gatekeeper not configured")


def _require_wolf_api(module: Any) -> None:
    if not module.wolf_api.enabled():
        raise HTTPException(status_code=503, detail="wolf api not configured")


def _status_snapshot(module: Any, profile: dict[str, Any], can_control_gpu: bool, source_ip: str | None = None) -> dict[str, Any]:
    try:
        game_mode = module.game_mode.status()
    except Exception as exc:
        game_mode = {"status": "unavailable", "active": False, "error": safe_error_detail(exc, "failed to load game mode status")}

    if module.wolf_api.enabled():
        clients_raw = _safe_wolf_call(module.wolf_api.clients, "clients")
        pending_raw = _safe_wolf_call(module.wolf_api.pending_pair_requests, "requests")
        sessions_raw = _safe_wolf_call(module.wolf_api.sessions, "sessions")
        apps_raw = _safe_wolf_call(module.wolf_api.apps, "apps")
    else:
        disabled = {"success": False, "error": "wolf api not configured"}
        clients_raw = {**disabled, "clients": []}
        pending_raw = {**disabled, "requests": []}
        sessions_raw = {**disabled, "sessions": []}
        apps_raw = {**disabled, "apps": []}

    firewall = {"success": False, "enabled": module.wolf_gatekeeper.enabled(), "active_unlocks": []}
    if module.wolf_gatekeeper.enabled():
        firewall = _safe_wolf_call(module.wolf_gatekeeper.status, "active_unlocks")
        active_unlocks = firewall.get("active_unlocks")
        if isinstance(active_unlocks, list):
            set_game_stream_firewall_active_unlocks(len(active_unlocks))

    pending = _summarize_pending(pending_raw, source_ip=source_ip, include_secrets=True)
    return {
        "profile": profile,
        "can_control_gpu": can_control_gpu,
        "moonlight": {
            "host": module.settings.game_stream_moonlight_host,
            "ports": {
                "tcp": [47984, 47989, 48010],
                "udp": [47999, 48100, 48200],
            },
            "unlock_ttl_seconds": module.settings.game_stream_firewall_unlock_ttl_sec,
            "source_ip": source_ip or "",
        },
        "gpu": {"priority": _gpu_priority(game_mode), "game_mode": game_mode},
        "wolf": {
            "api_enabled": module.wolf_api.enabled(),
            "clients": _summarize_clients(clients_raw),
            "pending_pair_requests": pending,
            "sessions": _as_list(sessions_raw, ("sessions", "data")),
            "apps": _as_list(apps_raw, ("apps", "data")),
            "errors": [
                payload.get("error")
                for payload in (clients_raw, pending_raw, sessions_raw, apps_raw)
                if isinstance(payload.get("error"), str)
            ],
        },
        "firewall": firewall,
    }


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


def _dashboard_html(ctx: AuthContext) -> str:
    display_name = escape(ctx.username or ctx.email or "player")
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Wolf Game Stream</title>
  <style>
    :root {{
      color-scheme: dark;
      --bg: #101214;
      --panel: #191d21;
      --border: #303840;
      --text: #eef1f3;
      --muted: #a9b2bb;
      --accent: #6fd3b4;
      --warn: #f0b35a;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      min-height: 100vh;
      background: var(--bg);
      color: var(--text);
      font: 15px/1.5 system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }}
    main {{
      width: min(960px, calc(100vw - 32px));
      margin: 0 auto;
      padding: 32px 0;
    }}
    header {{
      display: flex;
      align-items: end;
      justify-content: space-between;
      gap: 16px;
      border-bottom: 1px solid var(--border);
      padding-bottom: 18px;
      margin-bottom: 20px;
    }}
    h1 {{ margin: 0; font-size: 28px; font-weight: 700; }}
    h2 {{ margin: 0 0 12px; font-size: 18px; }}
    .muted {{ color: var(--muted); }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 16px; }}
    section {{
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 18px;
    }}
    dl {{ display: grid; grid-template-columns: max-content 1fr; gap: 8px 12px; margin: 0; }}
    dt {{ color: var(--muted); }}
    dd {{ margin: 0; overflow-wrap: anywhere; }}
    .row {{ display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }}
    select, input, button {{
      border: 1px solid var(--border);
      border-radius: 6px;
      background: #11161a;
      color: var(--text);
      padding: 9px 10px;
      font: inherit;
    }}
    button {{ cursor: pointer; min-width: 96px; }}
    button.primary {{ border-color: #2a8069; background: #13634f; }}
    button.stop {{ border-color: #8d5520; background: #663916; }}
    button:disabled {{ opacity: .45; cursor: progress; }}
    pre {{
      min-height: 120px;
      max-height: 300px;
      overflow: auto;
      margin: 0;
      padding: 12px;
      border-radius: 6px;
      background: #0b0e11;
      border: 1px solid var(--border);
      white-space: pre-wrap;
      overflow-wrap: anywhere;
    }}
    .pill {{
      display: inline-flex;
      align-items: center;
      border: 1px solid var(--border);
      border-radius: 999px;
      padding: 4px 9px;
      color: var(--muted);
    }}
    .ok {{ color: var(--accent); }}
    .warn {{ color: var(--warn); }}
  </style>
</head>
<body>
  <main>
    <header>
      <div>
        <h1>Wolf Game Stream</h1>
        <div class="muted">Signed in as {display_name}</div>
      </div>
      <span class="pill" id="session-state">checking</span>
    </header>
    <div class="grid">
      <section>
        <h2>Profile</h2>
        <dl id="profile"></dl>
      </section>
      <section>
        <h2>Game Mode</h2>
        <dl id="status"></dl>
      </section>
      <section>
        <h2>Controls</h2>
        <div class="row">
          <select id="game">
            <option value="arc-raiders">Arc Raiders</option>
            <option value="satisfactory">Satisfactory</option>
            <option value="steam">Steam</option>
            <option value="wolf">Wolf</option>
          </select>
          <input id="note" placeholder="note" aria-label="note">
        </div>
        <div class="row" style="margin-top: 12px">
          <button class="primary" id="start">Start</button>
          <button class="stop" id="stop">Stop</button>
          <button id="refresh">Refresh</button>
        </div>
      </section>
      <section>
        <h2>Result</h2>
        <pre id="result">Ready.</pre>
      </section>
    </div>
  </main>
  <script>
    const result = document.getElementById("result");
    const state = document.getElementById("session-state");
    const profile = document.getElementById("profile");
    const status = document.getElementById("status");
    const buttons = [...document.querySelectorAll("button")];

    function setBusy(busy) {{
      buttons.forEach((button) => button.disabled = busy);
    }}

    function renderList(target, data) {{
      target.innerHTML = "";
      Object.entries(data).forEach(([key, value]) => {{
        const dt = document.createElement("dt");
        const dd = document.createElement("dd");
        dt.textContent = key.replaceAll("_", " ");
        dd.textContent = typeof value === "object" ? JSON.stringify(value) : String(value);
        target.append(dt, dd);
      }});
    }}

    async function request(path, options = {{}}) {{
      const response = await fetch(path, {{
        credentials: "same-origin",
        headers: {{"content-type": "application/json"}},
        ...options,
      }});
      const text = await response.text();
      let body;
      try {{ body = JSON.parse(text); }} catch {{ body = text; }}
      if (!response.ok) throw new Error(JSON.stringify(body));
      return body;
    }}

    async function refresh() {{
      setBusy(true);
      try {{
        const [profileData, statusData] = await Promise.all([
          request("/api/game-stream/me"),
          request("/api/admin/game-mode/status"),
        ]);
        renderList(profile, profileData);
        renderList(status, statusData);
        state.textContent = statusData.active ? "game mode active" : "idle";
        state.className = statusData.active ? "pill ok" : "pill";
        result.textContent = JSON.stringify({{profile: profileData, game_mode: statusData}}, null, 2);
      }} catch (error) {{
        state.textContent = "attention";
        state.className = "pill warn";
        result.textContent = String(error.message || error);
      }} finally {{
        setBusy(false);
      }}
    }}

    async function action(kind) {{
      setBusy(true);
      try {{
        const body = {{
          game: document.getElementById("game").value,
          note: document.getElementById("note").value,
        }};
        const data = await request(`/api/admin/game-mode/${{kind}}`, {{
          method: "POST",
          body: JSON.stringify(body),
        }});
        result.textContent = JSON.stringify(data, null, 2);
        await refresh();
      }} catch (error) {{
        result.textContent = String(error.message || error);
      }} finally {{
        setBusy(false);
      }}
    }}

    document.getElementById("start").addEventListener("click", () => action("start"));
    document.getElementById("stop").addEventListener("click", () => action("stop"));
    document.getElementById("refresh").addEventListener("click", refresh);
    refresh();
  </script>
</body>
</html>"""


def _register_dashboard_routes(app: FastAPI, require_auth: Callable, deps: Callable[[], Any]) -> None:
    @app.get("/", response_class=HTMLResponse)
    @app.get("/game-stream", response_class=HTMLResponse)
    def get_game_stream_dashboard(ctx: AuthContext = Depends(require_auth)) -> HTMLResponse:
        """Return the authenticated Wolf game-stream control surface."""

        return HTMLResponse(_dashboard_html(ctx))

    @app.get("/api/game-stream/me")
    def get_game_stream_profile(ctx: AuthContext = Depends(require_auth)) -> JSONResponse:
        """Return the Wolf profile policy for the authenticated Keycloak user."""

        module = deps()
        return JSONResponse(module.game_stream_profiles.profile_for(ctx.username or "", ctx.groups))

    @app.get("/api/game-stream/status")
    def get_game_stream_status(request: Request, ctx: AuthContext = Depends(require_auth)) -> JSONResponse:
        """Return Wolf, Moonlight firewall, and GPU state for game-stream users."""

        module = deps()
        profile = _require_game_stream_access(module, ctx)
        clean_source_ip = _clean_query_source_ip(request)
        return JSONResponse(_status_snapshot(module, profile, _is_game_stream_admin(module, ctx), clean_source_ip))


def _register_firewall_status_route(app: FastAPI, require_auth: Callable, deps: Callable[[], Any]) -> None:
    @app.get("/api/game-stream/firewall/status")
    def get_game_stream_firewall_status(ctx: AuthContext = Depends(require_auth)) -> JSONResponse:
        """Return the Moonlight firewall allowlist status for game-stream users."""

        module = deps()
        _require_game_stream_access(module, ctx)
        _require_gatekeeper(module)
        try:
            result = module.wolf_gatekeeper.status()
            active_unlocks = result.get("active_unlocks")
            if isinstance(active_unlocks, list):
                set_game_stream_firewall_active_unlocks(len(active_unlocks))
            return JSONResponse(result)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=safe_error_detail(exc, "wolf gatekeeper unavailable"))


def _register_firewall_unlock_route(app: FastAPI, require_auth: Callable, deps: Callable[[], Any]) -> None:
    @app.post("/api/game-stream/firewall/unlock")
    async def unlock_game_stream_firewall(request: Request, ctx: AuthContext = Depends(require_auth)) -> JSONResponse:
        """Temporarily allow the user's current IP to reach Moonlight ports."""

        module = deps()
        _require_game_stream_access(module, ctx)
        if not module.wolf_gatekeeper.enabled():
            record_game_stream_firewall_unlock("error")
            raise HTTPException(status_code=503, detail="wolf gatekeeper not configured")

        payload = await module._read_json_payload(request)
        ip = _clean_ip(payload.get("ip") or request.query_params.get("source_ip") or _source_ip(request))
        ttl_seconds = _bounded_firewall_ttl(module, payload)

        try:
            result = module.wolf_gatekeeper.unlock(ip, ttl_seconds, ctx.username or "unknown", ctx.username or None)
            record_game_stream_firewall_unlock("ok")
            module._record_event("game_stream_firewall_unlock", {"actor": ctx.username or "", "ip": ip, "ttl_seconds": ttl_seconds})
            return JSONResponse(result)
        except Exception as exc:
            record_game_stream_firewall_unlock("error")
            raise HTTPException(status_code=502, detail=safe_error_detail(exc, "wolf gatekeeper unlock failed"))


def _register_firewall_admin_unlock_route(app: FastAPI, require_auth: Callable, deps: Callable[[], Any]) -> None:
    @app.post("/api/admin/game-stream/firewall/unlock")
    async def admin_unlock_game_stream_firewall(request: Request, ctx: AuthContext = Depends(require_auth)) -> JSONResponse:
        """Temporarily allow any requested IP to reach Moonlight ports."""

        module = deps()
        module._require_admin(ctx)
        if not module.wolf_gatekeeper.enabled():
            record_game_stream_firewall_unlock("error")
            raise HTTPException(status_code=503, detail="wolf gatekeeper not configured")

        payload = await module._read_json_payload(request)
        ip = _clean_ip(payload.get("ip"))
        ttl_seconds = _bounded_firewall_ttl(module, payload)
        target_user = str(payload.get("target_user") or "").strip() or None

        try:
            result = module.wolf_gatekeeper.unlock(ip, ttl_seconds, ctx.username or "admin", target_user)
            record_game_stream_firewall_unlock("ok")
            module._record_event(
                "game_stream_firewall_admin_unlock",
                {"actor": ctx.username or "", "target_user": target_user or "", "ip": ip, "ttl_seconds": ttl_seconds},
            )
            return JSONResponse(result)
        except Exception as exc:
            record_game_stream_firewall_unlock("error")
            raise HTTPException(status_code=502, detail=safe_error_detail(exc, "wolf gatekeeper unlock failed"))


def _register_firewall_revoke_route(app: FastAPI, require_auth: Callable, deps: Callable[[], Any]) -> None:
    @app.post("/api/game-stream/firewall/revoke")
    async def revoke_game_stream_firewall(request: Request, ctx: AuthContext = Depends(require_auth)) -> JSONResponse:
        """Remove one Moonlight firewall unlock."""

        module = deps()
        _require_game_stream_access(module, ctx)
        _require_gatekeeper(module)
        payload = await module._read_json_payload(request)
        ip = _clean_ip(payload.get("ip") or request.query_params.get("source_ip") or _source_ip(request))
        try:
            return JSONResponse(module.wolf_gatekeeper.revoke(ip))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=safe_error_detail(exc, "wolf gatekeeper revoke failed"))


def _register_firewall_routes(app: FastAPI, require_auth: Callable, deps: Callable[[], Any]) -> None:
    _register_firewall_status_route(app, require_auth, deps)
    _register_firewall_unlock_route(app, require_auth, deps)
    _register_firewall_admin_unlock_route(app, require_auth, deps)
    _register_firewall_revoke_route(app, require_auth, deps)


def _pair_request_available(module: Any, pair_secret: str, source_ip: str | None) -> bool:
    pending = module.wolf_api.pending_pair_requests()
    return any(
        item.get("pair_secret") == pair_secret
        for item in _summarize_pending(pending, source_ip=source_ip, include_secrets=True)
    )


def _register_pairing_status_route(app: FastAPI, require_auth: Callable, deps: Callable[[], Any]) -> None:
    @app.get("/api/game-stream/pairing/status")
    def get_game_stream_pairing_status(request: Request, ctx: AuthContext = Depends(require_auth)) -> JSONResponse:
        """Return pending Moonlight pair requests and paired client names."""

        module = deps()
        _require_game_stream_access(module, ctx)
        _require_wolf_api(module)
        clean_source_ip = _clean_query_source_ip(request)
        try:
            pending = module.wolf_api.pending_pair_requests()
            clients = module.wolf_api.clients()
            return JSONResponse(
                {
                    "pending_pair_requests": _summarize_pending(
                        pending,
                        source_ip=None if _is_game_stream_admin(module, ctx) else clean_source_ip,
                        include_secrets=True,
                    ),
                    "clients": _summarize_clients(clients),
                }
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=safe_error_detail(exc, "wolf api unavailable"))


def _register_pairing_clients_route(app: FastAPI, require_auth: Callable, deps: Callable[[], Any]) -> None:
    @app.get("/api/game-stream/clients")
    def get_game_stream_clients(ctx: AuthContext = Depends(require_auth)) -> JSONResponse:
        """Return paired Moonlight client names for game-stream users."""

        module = deps()
        _require_game_stream_access(module, ctx)
        _require_wolf_api(module)
        try:
            return JSONResponse({"clients": _summarize_clients(module.wolf_api.clients())})
        except Exception as exc:
            raise HTTPException(status_code=502, detail=safe_error_detail(exc, "wolf api unavailable"))


def _register_pairing_submit_route(app: FastAPI, require_auth: Callable, deps: Callable[[], Any]) -> None:
    @app.post("/api/game-stream/pairing/submit-pin")
    async def submit_game_stream_pairing_pin(request: Request, ctx: AuthContext = Depends(require_auth)) -> JSONResponse:
        """Pair a pending Moonlight client with the supplied PIN."""

        module = deps()
        _require_game_stream_access(module, ctx)
        try:
            _require_wolf_api(module)
        except HTTPException:
            record_game_stream_pairing_attempt("error")
            raise

        payload = await module._read_json_payload(request)
        pair_secret = str(payload.get("pair_secret") or "").strip()
        pin = str(payload.get("pin") or "").strip()
        if not pair_secret:
            raise HTTPException(status_code=400, detail="missing pair_secret")
        if not pin:
            raise HTTPException(status_code=400, detail="missing pin")

        if not _is_game_stream_admin(module, ctx):
            source_ip = _clean_ip(payload.get("source_ip")) if payload.get("source_ip") else None
            try:
                allowed = _pair_request_available(module, pair_secret, source_ip)
            except Exception as exc:
                record_game_stream_pairing_attempt("error")
                raise HTTPException(status_code=502, detail=safe_error_detail(exc, "wolf api unavailable"))
            if not allowed:
                record_game_stream_pairing_attempt("forbidden")
                raise HTTPException(status_code=403, detail="pair request is not available for this user")

        try:
            result = module.wolf_api.pair_client(pair_secret, pin)
            record_game_stream_pairing_attempt("ok")
            module._record_event("game_stream_pairing", {"actor": ctx.username or "", "status": "ok"})
            return JSONResponse(result)
        except Exception as exc:
            record_game_stream_pairing_attempt("error")
            raise HTTPException(status_code=502, detail=safe_error_detail(exc, "wolf pairing failed"))


def _register_pairing_routes(app: FastAPI, require_auth: Callable, deps: Callable[[], Any]) -> None:
    _register_pairing_status_route(app, require_auth, deps)
    _register_pairing_clients_route(app, require_auth, deps)
    _register_pairing_submit_route(app, require_auth, deps)


def _register_admin_game_mode_routes(app: FastAPI, require_auth: Callable, deps: Callable[[], Any]) -> None:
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


def _register_game_mode_hook_routes(app: FastAPI, deps: Callable[[], Any]) -> None:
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


def _register_oauth_routes(app: FastAPI, require_auth: Callable, deps: Callable[[], Any]) -> None:
    @app.post("/api/admin/game-stream/wolf/oauth2/ensure")
    def ensure_wolf_oauth2(ctx: AuthContext = Depends(require_auth)) -> JSONResponse:
        """Ensure Keycloak and Vault state for the Wolf oauth2-proxy."""

        return _ensure_wolf_oauth2(deps(), ctx)

    @app.post("/api/admin/game-stream/sunshine/oauth2/ensure")
    def ensure_sunshine_oauth2_alias(ctx: AuthContext = Depends(require_auth)) -> JSONResponse:
        """Keep the old Sunshine route as a transition alias for Wolf."""

        return _ensure_wolf_oauth2(deps(), ctx)


def _register_game_routes(app: FastAPI, require_auth: Callable, deps: Callable[[], Any]) -> None:
    _register_dashboard_routes(app, require_auth, deps)
    _register_firewall_routes(app, require_auth, deps)
    _register_pairing_routes(app, require_auth, deps)
    _register_admin_game_mode_routes(app, require_auth, deps)
    _register_game_mode_hook_routes(app, deps)
    _register_oauth_routes(app, require_auth, deps)
