# openai-agents-bead

`openai-agents-bead` is a separately installable sandbox client for the OpenAI Agents SDK. It composes the SDK's E2B sandbox backend with bead's E2B-compatible endpoint. The package has its own import namespace and does not register an entry point or modify `agents`.

## Install

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install "openai-agents==0.27.0" "e2b==2.31.0" .
```

The package is currently installed from its private repository checkout. Its
runtime compatibility window is pinned to OpenAI Agents SDK 0.27.0 and E2B
Python SDK 2.31.0.

Set a bead organization key before constructing the client. The key is read from `BEAD_API_KEY` and is never placed in `SandboxRunConfig` options.

```sh
export BEAD_API_KEY='bead_...'
```

The adapter binds the E2B SDK to `https://api.bead.run` and `bead.run` for the lifetime of the process. `E2B_DOMAIN`, `E2B_API_URL`, and `E2B_API_KEY` may already be set only to the same values. `E2B_DEBUG`, `E2B_ACCESS_TOKEN`, and `E2B_SANDBOX_URL` are rejected because they would select a different runtime or credential. Use a separate process for another E2B endpoint.

## Example

```python
import asyncio

from agents import Runner, RunConfig
from agents.sandbox import SandboxAgent, SandboxRunConfig
from agents.sandbox.capabilities import Shell
from agents.sandbox.snapshot import NoopSnapshotSpec
from agents.testing import ScriptedModel, assistant_message, function_call
from openai_agents_bead import BeadSandboxClient, BeadSandboxOptions


async def main() -> None:
    model = ScriptedModel([
        [function_call("exec_command", {"cmd": "printf 'hello from bead\\n'"})],
        [assistant_message("done")],
    ])
    agent = SandboxAgent(name="bead demo", model=model, capabilities=[Shell()])
    result = await Runner.run(
        agent,
        "Run the command.",
        run_config=RunConfig(
            tracing_disabled=True,
            sandbox=SandboxRunConfig(
                client=BeadSandboxClient(),
                options=BeadSandboxOptions(template="base"),
                snapshot=NoopSnapshotSpec(),
            ),
        ),
    )
    model.assert_complete()
    outputs = [
        str(item.output)
        for item in result.new_items
        if item.type == "tool_call_output_item"
    ]
    assert any("hello from bead" in output for output in outputs)


asyncio.run(main())
```

Runner starts and closes sessions supplied through `client=`. For a session
supplied through `session=`, the application owns cleanup. Use `async with`
for normal use. If startup fails before entering the context, call
`await session.shutdown()` to release the sandbox.

The package supports plain bead sandboxes, Shell and PTY, file access, and the
SDK’s tar workspace snapshots. Files and processes persist across commands in
a live VM. A workspace snapshot restores workspace files into a replacement
VM. The package uses secure sessions with outbound internet access and
deletes them on close or at the VM timeout. Native snapshot persistence,
exposed ports, MCP provisioning, and custom network options are outside the
adapter’s option model.

Save and restore run state through the SDK. Session state uses the SDK’s
`e2b` format with the sandbox ID, manifest, and workspace snapshot reference.
Resume in a process configured for the same bead account, with access to the
trusted snapshot store. This package version supports state from the pinned
SDK version. Keep credentials on the application side.

## Development

The package is Apache-2.0 licensed. It targets `openai-agents==0.27.0` and `e2b==2.31.0`. See [release checks](RELEASE.md).
