import asyncio
from concurrent.futures import Future
from contextlib import suppress
from threading import Event

from logwarden.auth.schemas import LoginRequest
from logwarden.deployment.contracts import RemoteConnector
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.state import FailureCode
from logwarden.deployment.tunnel import verified_tunnel
from logwarden.desktop.api import DesktopApi
from logwarden.desktop.server_profiles import ServerProfile


class ServerConnection:
    def __init__(self, profile: ServerProfile, connector: RemoteConnector, login: LoginRequest | None):
        self.profile = profile
        self.connector = connector
        self._login = login
        self._task = None
        self._closed = Event()
        self.ready: Future[DesktopApi] = Future()

    async def _connect(self):
        self._task = asyncio.current_task()
        try:
            if self._closed.is_set():
                return
            async with self.connector.connect(self.profile.server) as session:
                async with verified_tunnel(session, self.profile.api_port) as address:
                    if self._login is None:
                        return

                    def connected():
                        return not self._closed.is_set() and not session.is_closed()

                    api = DesktopApi(address, connected=connected)
                    await asyncio.to_thread(api.login, self._login.username, self._login.password.get_secret_value())
                    self._login = None
                    if not connected():
                        raise SSHError(FailureCode.CONNECTION)
                    self.ready.set_result(api)
                    await session.wait_closed()
                    raise SSHError(FailureCode.CONNECTION)
        finally:
            self._login = None
            self._task = None
            self._closed.set()

    def run(self):
        try:
            asyncio.run(self._connect())
        except asyncio.CancelledError:
            pass

    def close(self):
        if self._closed.is_set():
            return
        self._closed.set()
        task = self._task
        if task is not None:
            with suppress(RuntimeError):
                task.get_loop().call_soon_threadsafe(task.cancel)
