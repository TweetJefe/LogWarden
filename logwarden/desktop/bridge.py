import asyncio
import json
import sys
from contextlib import AsyncExitStack, suppress

from pydantic import SecretStr, ValidationError

from logwarden.auth.schemas import LoginRequest
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.ssh import AsyncSSHConnector
from logwarden.deployment.tunnel import verified_tunnel
from logwarden.desktop.administration import ADMIN_ACTIONS, administration_request
from logwarden.desktop.api import AccessDenied, ApiError, DesktopApi, InvalidLogin, RateLimited, ResponseError, SessionExpired
from logwarden.desktop.maintenance_job import MaintenanceJob
from logwarden.desktop.profiles import Endpoint, Profiles
from logwarden.desktop.server_profiles import DuplicateProfile, ProfileError, ServerProfile
from logwarden.desktop.workspace import PERMISSIONS, workspace_request


class DesktopBridge:
    def __init__(self, profiles: Profiles | None = None):
        self.profiles = profiles or Profiles()
        self.api: DesktopApi | None = None
        self.server = None
        self.resources = AsyncExitStack()
        self.job: MaintenanceJob | None = None

    async def close(self):
        if self.job:
            await self.job.close()
            self.job = None
        api, self.api = self.api, None
        self.server = None
        try:
            if api:
                await asyncio.to_thread(api.logout)
        finally:
            await self.resources.aclose()

    def session(self):
        if not self.api or not self.api.profile:
            return None
        return {"server": self.server, "user": self.api.profile.model_dump(mode="json")}

    async def connect(self, request: dict, *, check: bool):
        profile = self.profiles.resolve(request["server"])
        credentials = None if check else LoginRequest.model_validate(request["credentials"])
        async with AsyncExitStack() as stack:
            if isinstance(profile, Endpoint):
                api = DesktopApi(profile.address)
                await asyncio.to_thread(api.check_ready)
            else:
                phrase = request.get("passphrase")
                connector = AsyncSSHConnector(
                    private_key=profile.private_key, passphrase=SecretStr(phrase) if phrase else None,
                )
                ssh = await stack.enter_async_context(connector.connect(profile.server))
                url = await stack.enter_async_context(verified_tunnel(ssh, profile.api_port))
                api = DesktopApi(url, connected=lambda: not ssh.is_closed())
            if check:
                return None
            await asyncio.to_thread(api.login, credentials.username, credentials.password.get_secret_value())
            self.resources = stack.pop_all()
            self.server = request["server"]
            self.api = api
            return self.session()

    async def dispatch(self, request: dict):
        action = request["action"]
        if action == "session":
            return self.session()
        if action == "logout":
            await self.close()
            return None
        if action == "refresh":
            if not self.api:
                raise SessionExpired()
            await asyncio.to_thread(self.api.refresh_profile)
            return self.session()
        if action in ADMIN_ACTIONS:
            if not self.api:
                raise SessionExpired()
            result = await asyncio.to_thread(administration_request, self.api, request)
            if not self.api.profile:
                await self.close()
            return result
        if action in PERMISSIONS:
            if not self.api:
                raise SessionExpired()
            return await asyncio.to_thread(workspace_request, self.api, request)
        if self.api:
            raise ValueError("Sign out first")
        if action == "maintenance":
            return dict(self.job.view) if self.job else None
        if action == "reply" and self.job:
            self.job.reply(request)
            return dict(self.job.view)
        if self.job and not self.job.task.done() and action != "servers":
            raise ValueError("Maintenance in progress")
        if action == "begin":
            profile = self.profiles.resolve(request["server"])
            if not isinstance(profile, ServerProfile):
                raise ValueError("SSH profile required")
            self.job = MaintenanceJob(profile, request)
            return dict(self.job.view)
        if action == "servers":
            return self.profiles.entries()
        if action == "save":
            return self.profiles.save(request["server"], request.get("previous"))
        if action == "remove":
            self.profiles.remove(request["server"])
            return None
        if action in {"login", "check"}:
            return await self.connect(request, check=action == "check")
        raise ValueError("Unsupported action")

    async def handle(self, request):
        try:
            return {"result": await self.dispatch(request)}
        except SessionExpired:
            with suppress(ApiError, SSHError):
                await self.close()
            return {"error": "expired"}
        except InvalidLogin:
            return {"error": "credentials"}
        except RateLimited:
            return {"error": "limited"}
        except AccessDenied:
            return {"error": "denied"}
        except DuplicateProfile:
            return {"error": "duplicate"}
        except ProfileError:
            return {"error": "storage"}
        except SSHError as error:
            return {"error": error.code.value}
        except ResponseError as error:
            codes = {400: "input", 404: "notFound", 409: "conflict", 422: "input"}
            return {"error": codes.get(error.status, "unavailable")}
        except ApiError:
            return {"error": "unavailable"}
        except (ValidationError, ValueError, TypeError, KeyError, RuntimeError, OSError):
            return {"error": "input"}


async def main():
    bridge = DesktopBridge()
    try:
        while line := await asyncio.to_thread(sys.stdin.buffer.readline):
            try:
                reply = await bridge.handle(json.loads(line))
            except Exception:
                reply = {"error": "bridge"}
            sys.stdout.buffer.write(json.dumps(reply, ensure_ascii=True).encode() + b"\n")
            sys.stdout.buffer.flush()
            del line, reply
    finally:
        with suppress(ApiError, SSHError):
            await bridge.close()


if __name__ == "__main__":
    asyncio.run(main())
