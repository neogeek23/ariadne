from __future__ import annotations

from typing import Any
import textwrap

from ..k8s.exec import ExecError, PodExecutor
from ..k8s.pods import PodSelectionError
from ..settings import settings


_WGER_SYNC_SCRIPT = textwrap.dedent(
    """
    from __future__ import annotations

    import os
    import sys

    import django


    def _env(name: str, default: str = "") -> str:
        value = os.getenv(name, default)
        return value.strip() if isinstance(value, str) else ""


    def _setup_django() -> None:
        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "settings.main")
        django.setup()


    def _set_default_gym(user) -> None:
        try:
            from wger.gym.models import GymConfig
        except Exception:
            return

        try:
            config = GymConfig.objects.first()
        except Exception:
            return

        if not config or not getattr(config, "default_gym", None):
            return

        profile = getattr(user, "userprofile", None)
        if not profile or getattr(profile, "gym", None):
            return

        profile.gym = config.default_gym
        profile.save()


    def _ensure_profile(user) -> None:
        profile = getattr(user, "userprofile", None)
        if not profile:
            return
        if hasattr(profile, "email_verified") and not profile.email_verified:
            profile.email_verified = True
        if hasattr(profile, "is_temporary") and profile.is_temporary:
            profile.is_temporary = False
        profile.save()


    def _ensure_admin(username: str, password: str, email: str) -> None:
        from django.contrib.auth.models import User

        if not username or not password:
            raise RuntimeError("admin username/password missing")

        user, created = User.objects.get_or_create(username=username)
        if created:
            user.is_active = True
        if not user.is_staff:
            user.is_staff = True
        if email:
            user.email = email
        user.set_password(password)
        user.save()

        _ensure_profile(user)
        _set_default_gym(user)
        print(f"ensured admin user {username}")


    def _ensure_user(username: str, password: str, email: str) -> None:
        from django.contrib.auth.models import User

        if not username or not password:
            raise RuntimeError("username/password missing")

        user, created = User.objects.get_or_create(username=username)
        if created:
            user.is_active = True
        if email and user.email != email:
            user.email = email
        user.set_password(password)
        user.save()

        _ensure_profile(user)
        _set_default_gym(user)
        action = "created" if created else "updated"
        print(f"{action} user {username}")


    def main() -> int:
        admin_user = _env("WGER_ADMIN_USERNAME")
        admin_password = _env("WGER_ADMIN_PASSWORD")
        admin_email = _env("WGER_ADMIN_EMAIL")

        username = _env("WGER_USERNAME") or _env("ONLY_USERNAME")
        password = _env("WGER_PASSWORD")
        email = _env("WGER_EMAIL")

        if not any([admin_user and admin_password, username and password]):
            print("no admin or user payload provided; exiting")
            return 0

        _setup_django()

        if admin_user and admin_password:
            _ensure_admin(admin_user, admin_password, admin_email)

        if username and password:
            _ensure_user(username, password, email)

        return 0


    if __name__ == "__main__":
        sys.exit(main())
    """
).strip()


def _wger_exec_command() -> str:
    return f"python3 - <<'PY'\n{_WGER_SYNC_SCRIPT}\nPY"


class WgerService:
    def __init__(self) -> None:
        self._executor = PodExecutor(
            settings.wger_namespace,
            settings.wger_pod_label,
            settings.wger_container,
        )

    def sync_user(self, username: str, email: str, password: str, wait: bool = True) -> dict[str, Any]:
        username = (username or "").strip()
        if not username:
            raise RuntimeError("missing username")
        if not password:
            raise RuntimeError("missing password")
        if not settings.wger_namespace:
            raise RuntimeError("wger sync not configured")

        env = {
            "WGER_USERNAME": username,
            "WGER_EMAIL": email,
            "WGER_PASSWORD": password,
        }

        try:
            result = self._executor.exec(
                _wger_exec_command(),
                env=env,
                timeout_sec=settings.wger_user_sync_wait_timeout_sec,
                check=True,
            )
        except (ExecError, PodSelectionError, TimeoutError) as exc:
            return {"status": "error", "detail": str(exc)}

        output = (result.stdout or result.stderr).strip()
        return {"status": "ok", "detail": output}

    def ensure_admin(self, wait: bool = False) -> dict[str, Any]:
        if not settings.wger_namespace:
            raise RuntimeError("wger admin sync not configured")
        if not settings.wger_admin_username or not settings.wger_admin_password:
            return {"status": "error", "detail": "admin credentials missing"}
        env = {
            "WGER_ADMIN_USERNAME": settings.wger_admin_username,
            "WGER_ADMIN_PASSWORD": settings.wger_admin_password,
            "WGER_ADMIN_EMAIL": settings.wger_admin_email,
        }

        try:
            result = self._executor.exec(
                _wger_exec_command(),
                env=env,
                timeout_sec=settings.wger_user_sync_wait_timeout_sec,
                check=True,
            )
        except (ExecError, PodSelectionError, TimeoutError) as exc:
            return {"status": "error", "detail": str(exc)}

        output = (result.stdout or result.stderr).strip()
        return {"status": "ok", "detail": output}


wger = WgerService()
