import json
from uuid import uuid4

import pytest
from agents.sandbox import Manifest, SandboxRunConfig
from agents.sandbox.session import BaseSandboxClientOptions, SandboxSessionState
from agents.sandbox.snapshot import NoopSnapshot

from openai_agents_bead import BeadSandboxClient, BeadSandboxOptions


@pytest.fixture
def client(monkeypatch):
    for name in (
        "E2B_API_KEY",
        "E2B_DOMAIN",
        "E2B_API_URL",
        "E2B_DEBUG",
        "E2B_SANDBOX_URL",
        "E2B_ACCESS_TOKEN",
        "E2B_VALIDATE_API_KEY",
    ):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BEAD_API_KEY", "bead_test.not-a-real-key")
    return BeadSandboxClient()


def test_registered_options_round_trip_for_runner(client):
    options = BeadSandboxOptions(timeout=123, metadata={"suite": "contract"})
    wire = json.loads(options.model_dump_json())
    assert BaseSandboxClientOptions.parse(wire) == options
    assert isinstance(BaseSandboxClientOptions.parse(wire), BeadSandboxOptions)
    config = SandboxRunConfig(client=client, options=options)
    assert config.client is client
    assert config.options == options


@pytest.mark.parametrize(
    "fields",
    [
        {"timeout": -1},
        {"timeout": "not-an-int"},
        {"metadata": {"key": ["not", "a", "string"]}},
        {"exposed_ports": [80]},
        {"allow_internet_access": False},
        {"api_url": "https://example.invalid"},
        {"sandbox_type": "e2b_code_interpreter"},
    ],
)
def test_malformed_or_unsupported_options_fail(fields):
    payload = {"type": BeadSandboxOptions.model_fields["type"].default, **fields}
    with pytest.raises((ValueError, TypeError)):
        BaseSandboxClientOptions.parse(payload)


def test_e2b_state_round_trip(client):
    payload = {
        "type": "e2b",
        "session_id": str(uuid4()),
        "sandbox_id": str(uuid4()),
        "manifest": Manifest().model_dump(mode="json"),
        "snapshot": NoopSnapshot(id="test").model_dump(mode="json"),
        "on_timeout": "kill",
        "auto_resume": False,
    }
    state = client.deserialize_session_state(payload)
    exported = json.loads(json.dumps(client.serialize_session_state(state)))
    assert exported["type"] == client.backend_id == "e2b"
    assert exported["sandbox_id"] == payload["sandbox_id"]
    assert SandboxSessionState.parse(exported) == state
    assert client.deserialize_session_state(exported) == state
    assert "bead_test.not-a-real-key" not in json.dumps(exported)
    with pytest.raises((ValueError, TypeError)):
        client.deserialize_session_state({**exported, "sandbox_id": []})


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("E2B_API_URL", "https://example.invalid"),
        ("E2B_SANDBOX_URL", "https://example.invalid"),
        ("E2B_DOMAIN", "example.invalid"),
        ("E2B_API_KEY", "e2b_different"),
        ("E2B_ACCESS_TOKEN", "synthetic"),
        ("E2B_DEBUG", "true"),
    ],
)
def test_conflicting_connection_is_refused(client, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises((ValueError, RuntimeError)) as exc:
        BeadSandboxClient()
    assert value not in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unsupported",
    [
        {"sandbox_type": "e2b_code_interpreter"},
        {"exposed_ports": (80,)},
        {"workspace_persistence": "snapshot"},
        {"on_timeout": "pause"},
        {"pause_on_exit": True},
        {"allow_internet_access": False},
    ],
)
async def test_foreign_e2b_state_is_refused_before_resume(client, unsupported):
    wire = {
        "type": "e2b",
        "session_id": str(uuid4()),
        "sandbox_id": str(uuid4()),
        "manifest": Manifest().model_dump(mode="json"),
        "snapshot": NoopSnapshot(id="test").model_dump(mode="json"),
        "on_timeout": "kill",
        "auto_resume": False,
        **unsupported,
    }
    with pytest.raises((ValueError, TypeError)):
        await client.resume(SandboxSessionState.parse(wire))
