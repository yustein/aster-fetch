"""Real wire and concurrent storage regressions for opt-in project observations."""

from __future__ import annotations

import os
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from aster_search import observations
from aster_search.observations import ObservationStore

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX private storage")
SOURCE = "https://example.org/catalogue#chapter-2"
WHEN = "2026-01-01T13:00:00+01:00"
NOTE = "Observed title: İstanbul"


def test_writes_are_atomic_bounded_and_scoped(tmp_path, monkeypatch):
    private = tmp_path / "first"
    private.mkdir(mode=0o700)
    store = ObservationStore(str(private))
    other = tmp_path / "second"
    other.mkdir(mode=0o700)
    separate_store = ObservationStore(str(other))
    monkeypatch.setattr(observations, "MAX_OBSERVATIONS", 1)
    key = uuid4()
    with ThreadPoolExecutor(max_workers=8) as workers:
        results = list(workers.map(lambda _: store.save(key, SOURCE, WHEN, NOTE), range(12)))
    assert sum(result["created"] for result in results) == 1
    assert len({result["revision"] for result in results}) == 1
    revision = UUID(results[0]["revision"])
    assert (private / "observations.sqlite3").stat().st_mode & 0o077 == 0
    assert store.save(key, SOURCE, WHEN, "different")["status"] == "conflict"
    assert store.save(uuid4(), SOURCE, WHEN, NOTE)["status"] == "limit_reached"
    assert separate_store.get(key)["status"] == "not_found"
    assert store.delete(key, revision)["deleted"]
    new_revision = store.save(key, SOURCE, WHEN, NOTE)["revision"]
    assert new_revision != str(revision)
    assert store.delete(key, revision)["status"] == "conflict"
    assert store.get(key)["observation"]["revision"] == new_revision


def test_private_store_and_file_required(tmp_path):
    with pytest.raises(ValueError):
        ObservationStore("relative-directory")
    unsafe = tmp_path / "unsafe"
    unsafe.mkdir(mode=0o700)
    unsafe.chmod(0o755)
    with pytest.raises(ValueError):
        ObservationStore(str(unsafe))
    (tmp_path / "alias").symlink_to(unsafe)
    with pytest.raises(ValueError):
        ObservationStore(str(tmp_path / "alias"))
    database = tmp_path / "observations.sqlite3"
    target = tmp_path / "other.sqlite3"
    target.write_bytes(b"untouched")
    database.symlink_to(target)
    with pytest.raises(OSError):
        ObservationStore(str(tmp_path))
    assert target.read_bytes() == b"untouched"
    database.unlink()
    database.touch(mode=0o600)
    database.chmod(0o644)
    with pytest.raises(ValueError):
        ObservationStore(str(tmp_path))


@pytest.mark.parametrize(("url", "observed_at", "note"), [
    ("file:///tmp/example", WHEN, NOTE),
    ("https://user:password@example.org", WHEN, NOTE),
    (SOURCE, "2026-01-01", NOTE),
    (SOURCE, WHEN, "  "),
    (SOURCE, WHEN, "a" * 4097),
])
def test_invalid_input_leaves_no_record(tmp_path, url, observed_at, note):
    store = ObservationStore(str(tmp_path))
    key = uuid4()
    with pytest.raises(ValueError):
        store.save(key, url, observed_at, note)
    assert store.get(key)["status"] == "not_found"


@asynccontextmanager
async def observation_client(directory):
    env = {k: v for k, v in os.environ.items() if not k.startswith("ASTER_SEARCH_")}
    env["ASTER_SEARCH_OBSERVATION_DIR"] = str(directory)
    params = StdioServerParameters(command=sys.executable, args=["-m", "aster_search", "serve"], env=env)
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        yield session


async def test_observation_mcp_restart_and_cleanup(tmp_path):
    key = str(uuid4())
    lookup = {"observation_id": key}
    args = {**lookup, "source_url": SOURCE, "observed_at": WHEN, "note": NOTE}
    async with observation_client(tmp_path) as session:
        tools = {t.name: t for t in (await session.list_tools()).tools}
        assert len(tools) == 17
        assert tools["get_source_observation"].annotations.readOnlyHint
        for name in ("save_source_observation", "delete_source_observation"):
            assert tools[name].annotations.readOnlyHint is False
            assert tools[name].annotations.openWorldHint is False
        assert tools["delete_source_observation"].annotations.destructiveHint
        assert tools["save_source_observation"].annotations.destructiveHint is False
        assert (await session.call_tool("capabilities", {})).structuredContent["project_observations"]
        saved = (await session.call_tool("save_source_observation", args)).structuredContent
        assert saved["created"] and saved["status"] == "ok"
        assert (await session.call_tool("get_source_observation", {"observation_id": "../other"})).isError
    async with observation_client(tmp_path) as session:
        retry = (await session.call_tool("save_source_observation", args)).structuredContent
        assert retry["revision"] == saved["revision"] and not retry["created"]
        record = (await session.call_tool("get_source_observation", lookup)).structuredContent["observation"]
        assert (record["source_url"], record["note"], record["observed_at"]) == (
            SOURCE, NOTE, "2026-01-01T12:00:00+00:00",
        )
        assert record["source_verification"] == "caller_supplied_unverified"
        deleted = await session.call_tool("delete_source_observation", {**lookup, "expected_revision": saved["revision"]})
        assert deleted.structuredContent["deleted"]
        assert (await session.call_tool("get_source_observation", lookup)).structuredContent["status"] == "not_found"
