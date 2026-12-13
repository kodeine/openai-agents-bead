"""Run from a clean installation with BEAD_API_KEY and BEAD_LIVE=1."""

import asyncio
import io
import os
import shlex
from contextlib import AsyncExitStack
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from agents import RunConfig, Runner, function_tool
from agents.run_state import RunState
from agents.sandbox import SandboxAgent, SandboxRunConfig
from agents.sandbox.capabilities import Shell
from agents.sandbox.errors import WorkspaceArchiveWriteError
from agents.sandbox.snapshot import LocalSnapshot, LocalSnapshotSpec, NoopSnapshotSpec
from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call
from e2b import AsyncSandbox
from e2b.exceptions import SandboxNotFoundException

from openai_agents_bead import BeadSandboxClient, BeadSandboxOptions

TEST_LANE = os.getenv("BEAD_TEST_LANE", "openai-agents-bead")

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(os.getenv("BEAD_LIVE") != "1", reason="requires a bead account"),
]


class ObservedClient(BeadSandboxClient):
    """Record resources without replacing the SDK session."""

    def __init__(self):
        super().__init__()
        self.ids = []

    async def create(self, **kwargs):
        session = await super().create(**kwargs)
        self.ids.append(session.state.sandbox_id)
        return session

    async def resume(self, state):
        session = await super().resume(state)
        self.ids.append(session.state.sandbox_id)
        return session


@pytest.fixture
def options():
    return BeadSandboxOptions(timeout=120, metadata={"lane": TEST_LANE})


@pytest_asyncio.fixture
async def client():
    client = ObservedClient()
    try:
        yield client
    finally:
        for sandbox_id in dict.fromkeys(client.ids):
            await AsyncSandbox.kill(sandbox_id)


def config(client, options, snapshot=None):
    return RunConfig(
        tracing_disabled=True,
        sandbox=SandboxRunConfig(
            client=client, options=options, snapshot=snapshot or NoopSnapshotSpec()
        ),
    )


def shell_agent(*steps, tools=None):
    model = ScriptedModel(list(steps))
    agent = SandboxAgent(
        name="bead conformance", model=model, capabilities=[Shell()], tools=tools or []
    )
    return agent, model


def command(text, call_id="command", *, tty=False):
    return [function_call("exec_command", {"cmd": text, "tty": tty}, call_id=call_id)]


def tool_output(result):
    return " ".join(
        str(item.output)
        for item in result.new_items
        if item.type == "tool_call_output_item"
    )


async def assert_deleted(*sandbox_ids):
    assert sandbox_ids
    for sandbox_id in sandbox_ids:
        with pytest.raises(SandboxNotFoundException):
            await AsyncSandbox.get_info(sandbox_id)


@pytest.mark.parametrize(
    ("cmd", "expected"),
    [
        ("test -t 1 && printf '%s' runner-fresh-ok", "runner-fresh-ok"),
        ("printf '%s\\n' runner-tool-error >&2; exit 23", "runner-tool-error"),
    ],
)
async def test_runner_owns_fresh_session(client, options, cmd, expected):
    agent, model = shell_agent(
        command(cmd, tty=expected == "runner-fresh-ok"), [assistant_message("done")]
    )
    result = await Runner.run(
        agent, "Run the command", run_config=config(client, options)
    )
    output = tool_output(result)
    assert expected in output
    if expected == "runner-tool-error":
        assert "23" in output
    model.assert_complete()
    await assert_deleted(*client.ids)


@pytest.mark.parametrize("failure", ["timeout", "cancel"])
async def test_runner_cleans_up_interrupted_work(client, options, failure):
    started = asyncio.Event()

    async def wait_for_interrupt(_call):
        started.set()
        await asyncio.Event().wait()

    agent, _ = shell_agent(ModelStep.respond(wait_for_interrupt))
    task = asyncio.create_task(
        Runner.run(agent, "Wait here", run_config=config(client, options))
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=30)
        assert len(client.ids) == 1
        info = await AsyncSandbox.get_info(client.ids[0])
        assert info.metadata["lane"] == TEST_LANE
        if failure == "timeout":
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(task, timeout=0.1)
        else:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        await assert_deleted(*client.ids)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_runner_cleans_up_partial_startup(client, options, tmp_path):
    (tmp_path / "invalid.tar").write_bytes(b"invalid archive")
    agent, _ = shell_agent([assistant_message("never reached")])
    snapshot = LocalSnapshot(id="invalid", base_path=tmp_path)
    with pytest.raises(WorkspaceArchiveWriteError):
        await Runner.run(
            agent, "Load invalid snapshot", run_config=config(client, options, snapshot)
        )
    await assert_deleted(*client.ids)


async def test_application_owns_live_session_and_files(client, options):
    session = await client.create(options=options)
    async with session:
        path = Path("/workspace/live.txt")
        await session.write(path, io.BytesIO(b"application-owned"))
        agent, model = shell_agent(command("cat live.txt"), [assistant_message("done")])
        result = await Runner.run(
            agent,
            "Read my file",
            run_config=RunConfig(
                tracing_disabled=True, sandbox=SandboxRunConfig(session=session)
            ),
        )
        model.assert_complete()
        assert "application-owned" in tool_output(result)
        with await session.read(path) as data:
            assert data.read() == b"application-owned"
        assert await session.running()
    await assert_deleted(*client.ids)


async def test_persisted_runner_resume_restores_tar_snapshot(client, options, tmp_path):
    @function_tool(needs_approval=True)
    def approve_resume() -> str:
        return "approved"

    first_agent, first_model = shell_agent(
        command("printf '%s' persisted-workspace > resume.txt"),
        [function_call("approve_resume", {}, call_id="approve")],
        tools=[approve_resume],
    )
    snapshot = LocalSnapshotSpec(base_path=tmp_path)
    first = await Runner.run(
        first_agent,
        "Write a file and pause",
        run_config=config(client, options, snapshot),
    )
    assert len(first.interruptions) == 1
    first_model.assert_complete()
    await assert_deleted(*client.ids)
    assert len(list(tmp_path.glob("*.tar"))) == 1

    resumed_agent, resumed_model = shell_agent(
        command("cat resume.txt", "read-restored"),
        [assistant_message("done")],
        tools=[approve_resume],
    )
    restored = await RunState.from_json(resumed_agent, first.to_state().to_json())
    restored.approve(restored.get_interruptions()[0])
    result = await Runner.run(
        resumed_agent, restored, run_config=config(client, options, snapshot)
    )
    resumed_model.assert_complete()
    assert "persisted-workspace" in tool_output(result)
    assert len(set(client.ids)) == 2
    await assert_deleted(*client.ids)


async def test_guest_files_network_and_process_stay_in_their_vm(
    client, options, tmp_path
):
    sentinel = tmp_path / "host-only.txt"
    sentinel.write_text("host-only")
    marker = uuid4().hex
    guest_file = Path("/workspace/isolation.txt")

    async with AsyncExitStack() as stack:
        first = await stack.enter_async_context(await client.create(options=options))
        second = await stack.enter_async_context(await client.create(options=options))
        assert first.state.sandbox_id != second.state.sandbox_id
        assert (await first.exec(f"test ! -e {shlex.quote(str(sentinel))}")).ok()
        assert (await first.exec('test -z "$BEAD_API_KEY$E2B_API_KEY"')).ok()
        await first.write(guest_file, io.BytesIO(marker.encode()))
        assert (await first.exec("cat isolation.txt")).stdout.strip() == marker.encode()
        assert (await second.exec("test ! -e isolation.txt")).ok()

        launch = await first.exec(
            "nohup python3 -m http.server 38417 --bind 127.0.0.1 "
            ">/tmp/adapter-http.log 2>&1 </dev/null & echo $!"
        )
        assert launch.ok()
        pid = int(launch.stdout.strip())
        fetch = "curl -fsS --retry 3 --retry-connrefused --max-time 4 http://127.0.0.1:38417/isolation.txt"
        assert (await first.exec(fetch)).stdout.strip() == marker.encode()
        assert (await first.exec(f"kill -0 {pid}")).ok()
        probe = (
            "curl -fsS --max-time 2 http://127.0.0.1:38417/isolation.txt >/dev/null 2>&1; "
            "test $? -eq 7"
        )
        assert (await second.exec(probe)).ok()
    assert sentinel.read_text() == "host-only"
    await assert_deleted(*client.ids)
