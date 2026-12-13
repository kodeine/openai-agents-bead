"""Thin, process-bound bead adapter over the Agents SDK E2B backend."""

from __future__ import annotations

import os
from threading import Lock
from typing import Literal

from agents.extensions.sandbox.e2b import (
    E2BSandboxClient,
    E2BSandboxClientOptions,
    E2BSandboxSessionState,
    E2BSandboxType,
)
from agents.sandbox import Manifest
from agents.sandbox.session import (
    BaseSandboxClient,
    BaseSandboxClientOptions,
    SandboxSession,
    SandboxSessionState,
)
from agents.sandbox.session.dependencies import Dependencies
from agents.sandbox.session.manager import Instrumentation
from agents.sandbox.snapshot import SnapshotBase, SnapshotSpec
from pydantic import ConfigDict, Field

BEAD_DOMAIN = "bead.run"
BEAD_API_URL = "https://api.bead.run"
BEAD_API_KEY_ENV = "BEAD_API_KEY"

_CONNECTION_LOCK = Lock()
_FIXED_SETTINGS = {
    "E2B_DOMAIN": BEAD_DOMAIN,
    "E2B_API_URL": BEAD_API_URL,
    "E2B_VALIDATE_API_KEY": "false",
}
_FORBIDDEN_SETTINGS = ("E2B_ACCESS_TOKEN", "E2B_DEBUG", "E2B_SANDBOX_URL")


def _bind_bead_connection() -> None:
    """Bind the SDK to bead once, rejecting ambiguous settings before mutation."""
    api_key = os.environ.get(BEAD_API_KEY_ENV)
    if not api_key:
        raise RuntimeError(
            f"{BEAD_API_KEY_ENV} must be set before creating a bead client"
        )

    with _CONNECTION_LOCK:
        conflicts: list[str] = []
        for name, expected in _FIXED_SETTINGS.items():
            current = os.environ.get(name)
            if current is not None and current != expected:
                conflicts.append(name)
        for name in _FORBIDDEN_SETTINGS:
            if name in os.environ:
                conflicts.append(name)
        current_key = os.environ.get("E2B_API_KEY")
        if current_key is not None and current_key != api_key:
            conflicts.append("E2B_API_KEY")
        if conflicts:
            names = ", ".join(dict.fromkeys(conflicts))
            raise RuntimeError(f"conflicting E2B settings: {names}")
        os.environ.update(_FIXED_SETTINGS)
        os.environ["E2B_API_KEY"] = api_key


class BeadSandboxOptions(BaseSandboxClientOptions):
    """Typed creation settings for bead's plain E2B-compatible sandbox."""

    model_config = ConfigDict(
        arbitrary_types_allowed=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    type: Literal["bead"] = "bead"
    template: str | None = None
    timeout: int | None = Field(default=None, gt=0)
    metadata: dict[str, str] | None = None
    envs: dict[str, str] | None = None


def _delegate_options(options: BeadSandboxOptions) -> E2BSandboxClientOptions:
    return E2BSandboxClientOptions(
        sandbox_type=E2BSandboxType.E2B,
        template=options.template,
        timeout=options.timeout,
        metadata=options.metadata,
        envs=options.envs,
        secure=True,
        allow_internet_access=True,
        pause_on_exit=False,
        workspace_persistence="tar",
        on_timeout="kill",
        auto_resume=False,
    )


def _validate_state(state: SandboxSessionState) -> E2BSandboxSessionState:
    if not isinstance(state, E2BSandboxSessionState):
        raise TypeError("BeadSandboxClient expects an E2B sandbox session state")
    if state.sandbox_type not in (E2BSandboxType.E2B, E2BSandboxType.E2B.value):
        raise ValueError("bead state must use the plain e2b sandbox")
    if state.exposed_ports or state.mcp is not None:
        raise ValueError("bead state contains unsupported ports or MCP settings")
    if not state.secure or state.allow_internet_access is not True:
        raise ValueError(
            "bead state must use secure sessions with public egress enabled"
        )
    if state.pause_on_exit:
        raise ValueError("bead state must use kill-on-close cleanup")
    if state.workspace_persistence != "tar" or state.on_timeout != "kill":
        raise ValueError("bead state must use tar persistence and kill timeout cleanup")
    return state


class BeadSandboxClient(BaseSandboxClient[BeadSandboxOptions]):
    """Delegate bead execution to the Agents SDK's E2B session implementation.

    E2B 2.31.0 reads its connection configuration from process environment
    variables. Constructing this client claims those variables for this process.
    Use a separate process for another E2B endpoint.
    """

    backend_id = "e2b"

    def __init__(
        self,
        *,
        instrumentation: Instrumentation | None = None,
        dependencies: Dependencies | None = None,
    ) -> None:
        _bind_bead_connection()
        self._delegate = E2BSandboxClient(
            instrumentation=instrumentation,
            dependencies=dependencies,
        )

    async def create(
        self,
        *,
        snapshot: SnapshotSpec | SnapshotBase | None = None,
        manifest: Manifest | None = None,
        options: BeadSandboxOptions,
    ) -> SandboxSession:
        if not isinstance(options, BeadSandboxOptions):
            raise TypeError("BeadSandboxClient requires BeadSandboxOptions")
        _bind_bead_connection()
        return await self._delegate.create(
            snapshot=snapshot,
            manifest=manifest,
            options=_delegate_options(options),
        )

    async def delete(self, session: SandboxSession) -> SandboxSession:
        return await self._delegate.delete(session)

    async def resume(self, state: SandboxSessionState) -> SandboxSession:
        _bind_bead_connection()
        checked = _validate_state(state)
        return await self._delegate.resume(checked)

    def serialize_session_state(self, state: SandboxSessionState) -> dict[str, object]:
        return self._delegate.serialize_session_state(_validate_state(state))

    def deserialize_session_state(
        self, payload: dict[str, object]
    ) -> SandboxSessionState:
        return _validate_state(self._delegate.deserialize_session_state(payload))
