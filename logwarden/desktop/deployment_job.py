import asyncio
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import dataclass, field
from queue import SimpleQueue
from threading import Event

from logwarden.deployment.contracts import DeploymentEngine
from logwarden.deployment.docker_install import DockerRequest
from logwarden.deployment.schemas import DeploymentPlan
from logwarden.deployment.state import DeploymentState
from logwarden.users.schemas import UserCreate


@dataclass
class Prompt:
    request: DeploymentState | DockerRequest
    reply: Future = field(default_factory=Future, repr=False)


class DeploymentJob:
    def __init__(self):
        self.events: SimpleQueue[DeploymentState | Prompt] = SimpleQueue()
        self.stopping = Event()
        self._task = None

    async def _ask(self, request: DeploymentState | DockerRequest):
        prompt = Prompt(request)
        self.events.put(prompt)
        return await asyncio.wrap_future(prompt.reply)

    async def _confirm(self, request: DeploymentState | DockerRequest) -> bool:
        return await self._ask(request) is True

    async def _admin(self, state: DeploymentState) -> UserCreate | None:
        return await self._ask(state.await_admin())

    async def _deploy(self, engine: DeploymentEngine, plan: DeploymentPlan):
        self._task = asyncio.current_task()
        try:
            if self.stopping.is_set():
                return DeploymentState(plan=plan).cancel()
            return await engine.deploy(
                plan, confirm=self._confirm, on_progress=self.events.put,
                confirm_docker=self._confirm, request_admin=self._admin,
            )
        finally:
            self._task = None

    def run(self, engine: DeploymentEngine, plan: DeploymentPlan) -> DeploymentState | None:
        try:
            return asyncio.run(self._deploy(engine, plan))
        except asyncio.CancelledError:
            return None

    def cancel(self):
        if self.stopping.is_set():
            return
        self.stopping.set()
        task = self._task
        if task is not None:
            with suppress(RuntimeError):
                task.get_loop().call_soon_threadsafe(task.cancel)
