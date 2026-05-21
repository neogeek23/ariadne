from __future__ import annotations

from datetime import datetime, timezone
from html import escape
import secrets
from typing import Any, Callable

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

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


def _register_game_routes(app: FastAPI, require_auth: Callable, deps: Callable[[], Any]) -> None:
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
