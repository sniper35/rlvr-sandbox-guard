"""Production HTTP client tested against real loopback protocol fixtures.

These services model request ownership and lifetimes, not SGLang's GPU scheduler.
There is no monkeypatching of requests, responses, cleanup helpers, or UUIDs.
The timeout test shortens only the production 900-second read-timeout setting.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp import web

from slime.agent.adapters import common


REPLY = {
    "meta_info": {
        "output_token_logprobs": [[-0.25, 17], [-0.5, 23]],
        "finish_reason": {"type": "stop"},
    }
}


@asynccontextmanager
async def serve(app):
    runner = web.AppRunner(app, shutdown_timeout=0.2)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    address = runner.addresses[0]
    try:
        yield f"http://127.0.0.1:{address[1]}"
    finally:
        await runner.cleanup()


class Worker:
    """HTTP contract fixture: generation stays active until release or abort."""

    def __init__(self, abort_mode="ok", disconnect_generation=False):
        self.active = {}
        self.started = asyncio.Queue()
        self.abort_received = asyncio.Event()
        self.abort_release = asyncio.Event()
        self.abort_mode = abort_mode
        self.disconnect_generation = disconnect_generation
        self.aborts = []
        self.requests = []
        self.app = web.Application()
        self.app.router.add_post("/generate", self.generate)
        self.app.router.add_post("/abort_request", self.abort)
        # Unregistered GET /workers deliberately returns 404 for direct mode.

    async def generate(self, request):
        payload = await request.json()
        rid = payload["rid"]
        release = asyncio.Event()
        self.active[rid] = release
        self.requests.append((payload, dict(request.headers)))
        self.started.put_nowait(rid)
        if self.disconnect_generation:
            request.transport.close()
        try:
            await release.wait()
            return web.json_response(REPLY)
        finally:
            self.active.pop(rid, None)

    async def abort(self, request):
        payload = await request.json()
        self.aborts.append(payload)
        self.abort_received.set()
        if self.abort_mode == "blocked":
            await self.abort_release.wait()
        if self.abort_mode == "disconnect":
            request.transport.close()
            return web.Response()
        if self.abort_mode == "error":
            return web.Response(status=503)
        if payload.get("abort_all"):
            for release in self.active.values():
                release.set()
            self.active.clear()
        else:
            release = self.active.pop(payload.get("rid"), None)
            if release is not None:
                release.set()
        return web.json_response({"ok": True})

    def finish_all(self):
        self.abort_release.set()
        for release in list(self.active.values()):
            release.set()


class Router:
    def __init__(self, workers, owner, *, directory_status=200, payload=None):
        self.workers = workers
        self.owner = owner
        self.directory_status = directory_status
        self.payload = payload
        self.directory_reads = 0
        self.app = web.Application()
        self.app.router.add_get("/workers", self.directory)
        self.app.router.add_post("/generate", self.generate)
        # No abort endpoint: the historical bug posts to this router and gets 404.

    async def directory(self, request):
        self.directory_reads += 1
        if self.directory_status != 200:
            return web.Response(status=self.directory_status)
        data = self.payload
        if data is None:
            data = {"workers": [{"url": url + "/"} for url in self.workers]}
        return web.json_response(data)

    async def generate(self, request):
        payload = await request.json()
        key = request.headers.get("X-SMG-Routing-Key")
        async with aiohttp.ClientSession() as session:
            async with session.post(
                self.workers[self.owner] + "/generate",
                json=payload,
                headers={"X-SMG-Routing-Key": key} if key else None,
            ) as response:
                return web.Response(body=await response.read(), status=response.status,
                                    content_type="application/json")


def call(url, *, body=None, session=None):
    adapter = SimpleNamespace(
        logger=logging.getLogger("slime-component-test"),
        log_prefix="test",
        max_token_keys=("max_tokens",),
        stop_keys=("stop",),
        sglang_url=url,
    )
    return asyncio.create_task(common.call_sglang_generate(
        [1, 2, 3], session or common.Session(), body or {},
        adapter=adapter, session_id="test-session",
    ))


def assert_scoped_aborts(worker, rid):
    assert worker.aborts, "worker did not receive cleanup"
    assert all(p.get("rid") == rid and not p.get("abort_all") for p in worker.aborts), \
        "cleanup must target only the original request"


async def next_request(worker):
    return await asyncio.wait_for(worker.started.get(), timeout=2)


async def canceled(task):
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=3)


async def stop(tasks, workers):
    for worker in workers:
        worker.finish_all()
    for task in tasks:
        if not task.done():
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.parametrize("owner_index", [0, 1])
def test_router_cancellation_preserves_unrelated_request(owner_index):
    async def scenario():
        workers = [Worker(), Worker()]
        async with serve(workers[0].app) as first, serve(workers[1].app) as second:
            urls = [first, second]
            router = Router(urls, owner_index)
            async with serve(router.app) as router_url:
                unrelated = call(urls[1 - owner_index])
                unrelated_rid = await next_request(workers[1 - owner_index])
                target = call(router_url)
                rid = await next_request(workers[owner_index])
                try:
                    target.cancel()
                    await canceled(target)
                    assert rid not in workers[owner_index].active, "cancelled generation is still active"
                    assert unrelated_rid in workers[1 - owner_index].active, "unrelated generation was aborted"
                    assert not unrelated.done()
                    assert router.directory_reads >= 1
                    for worker in workers:
                        assert_scoped_aborts(worker, rid)
                    workers[1 - owner_index].active[unrelated_rid].set()
                    result = await asyncio.wait_for(unrelated, 2)
                    assert result.output_ids == [17, 23]
                finally:
                    await stop([target, unrelated], workers)
    asyncio.run(scenario())


def test_direct_worker_fallback():
    async def scenario():
        worker = Worker()
        async with serve(worker.app) as url:
            target = call(url)
            rid = await next_request(worker)
            try:
                target.cancel()
                await canceled(target)
                assert rid not in worker.active
                assert_scoped_aborts(worker, rid)
            finally:
                await stop([target], [worker])
    asyncio.run(scenario())


@pytest.mark.parametrize("failure_mode", ["disconnect", "error"])
def test_failed_peer_does_not_skip_owner(failure_mode):
    async def scenario():
        failed, owner = Worker(failure_mode), Worker()
        async with serve(failed.app) as first, serve(owner.app) as second:
            router = Router([first, second], 1)
            async with serve(router.app) as url:
                target = call(url)
                rid = await next_request(owner)
                try:
                    target.cancel()
                    await canceled(target)
                    assert rid not in owner.active, "peer failure skipped the live owner"
                    assert_scoped_aborts(owner, rid)
                finally:
                    await stop([target], [failed, owner])
    asyncio.run(scenario())


def test_slow_peer_does_not_delay_owner_dispatch():
    async def scenario():
        slow, owner = Worker("blocked"), Worker()
        async with serve(slow.app) as first, serve(owner.app) as second:
            router = Router([first, second], 1)
            async with serve(router.app) as url:
                target = call(url)
                rid = await next_request(owner)
                try:
                    target.cancel()
                    # The first abort cannot finish before this barrier is released.
                    # A sequential loop will never reach the owner within this bound.
                    try:
                        await asyncio.wait_for(owner.abort_received.wait(), timeout=2)
                    except TimeoutError:
                        pytest.fail("healthy peer did not receive cleanup while another peer was blocked")
                    assert rid not in owner.active
                    slow.abort_release.set()
                    await canceled(target)
                finally:
                    await stop([target], [slow, owner])
    asyncio.run(scenario())


def test_unusable_directory_entries_are_ignored():
    async def scenario():
        owner = Worker()
        async with serve(owner.app) as worker_url:
            router = Router([worker_url], 0, payload={
                "workers": [None, {}, {"url": None}, {"url": ""}, {"url": 9},
                            {"url": worker_url + "/"}],
            })
            async with serve(router.app) as url:
                target = call(url)
                rid = await next_request(owner)
                try:
                    target.cancel()
                    await canceled(target)
                    assert rid not in owner.active
                    assert_scoped_aborts(owner, rid)
                finally:
                    await stop([target], [owner])
    asyncio.run(scenario())


@pytest.mark.parametrize("directory_status,payload", [(503, None), (200, ["invalid"]), (200, {"workers": []})])
def test_discovery_failure_preserves_original_cancellation(directory_status, payload):
    async def scenario():
        owner = Worker()
        async with serve(owner.app) as worker_url:
            router = Router([worker_url], 0, directory_status=directory_status, payload=payload)
            async with serve(router.app) as url:
                target = call(url)
                await next_request(owner)
                try:
                    target.cancel()
                    await canceled(target)
                    assert owner.aborts == [], "unknown ownership must not cause global cancellation"
                finally:
                    await stop([target], [owner])
    asyncio.run(scenario())


def test_read_timeout_aborts_original_request(monkeypatch):
    original_timeout = aiohttp.ClientTimeout
    def short_generation_timeout(*args, **kwargs):
        if kwargs.get("sock_read") == 900:
            kwargs["sock_read"] = 0.15
        return original_timeout(*args, **kwargs)
    monkeypatch.setattr(aiohttp, "ClientTimeout", short_generation_timeout)

    async def scenario():
        owner = Worker()
        async with serve(owner.app) as worker_url:
            router = Router([worker_url], 0)
            async with serve(router.app) as url:
                target = call(url)
                rid = await next_request(owner)
                try:
                    # The exception is generated by aiohttp's actual socket read timer.
                    with pytest.raises(aiohttp.ServerTimeoutError):
                        await asyncio.wait_for(target, 3)
                    assert rid not in owner.active, "read timeout left generation active"
                    assert_scoped_aborts(owner, rid)
                finally:
                    await stop([target], [owner])
    asyncio.run(scenario())


def test_success_preserves_payload_and_outputs():
    async def scenario():
        owner = Worker()
        async with serve(owner.app) as worker_url:
            router = Router([worker_url], 0)
            async with serve(router.app) as url:
                session = common.Session(sampling_defaults={"temperature": 0.4, "max_new_tokens": 20},
                                         max_context_tokens=7)
                target = call(url, body={"max_tokens": 8, "stop": ["done"]}, session=session)
                rid = await next_request(owner)
                try:
                    owner.active[rid].set()
                    result = await asyncio.wait_for(target, 2)
                    assert result.prompt_ids == [1, 2, 3]
                    assert result.output_ids == [17, 23]
                    assert result.output_log_probs == [-0.25, -0.5]
                    assert result.finish_reason == "stop"
                    payload, headers = owner.requests[0]
                    assert payload["rid"] == rid
                    assert payload["input_ids"] == [1, 2, 3]
                    assert payload["return_logprob"] is True
                    assert payload["sampling_params"]["max_new_tokens"] == 4
                    assert payload["sampling_params"]["temperature"] == 0.4
                    assert payload["sampling_params"]["stop"] == ["done"]
                    assert headers["X-SMG-Routing-Key"] == "test-session"
                    assert owner.aborts == []
                    assert router.directory_reads == 0
                finally:
                    await stop([target], [owner])
    asyncio.run(scenario())


def test_transport_disconnect_preserves_client_error_and_cleans_up():
    async def scenario():
        owner = Worker(disconnect_generation=True)
        async with serve(owner.app) as url:
            target = call(url)
            rid = await next_request(owner)
            try:
                with pytest.raises(aiohttp.ClientError):
                    await asyncio.wait_for(target, 3)
                assert rid not in owner.active
                assert_scoped_aborts(owner, rid)
            finally:
                await stop([target], [owner])
    asyncio.run(scenario())


def test_stalled_peer_cleanup_is_bounded():
    async def scenario():
        slow, owner = Worker("blocked"), Worker()
        async with serve(slow.app) as first, serve(owner.app) as second:
            router = Router([first, second], 1)
            async with serve(router.app) as url:
                target = call(url)
                rid = await next_request(owner)
                try:
                    target.cancel()
                    # aiohttp rounds >=5-second total timeouts to the next clock
                    # second. Seven seconds allows that rounding plus scheduling.
                    done, _ = await asyncio.wait({target}, timeout=7)
                    assert target in done, "cleanup did not finish within its bounded HTTP timeout"
                    with pytest.raises(asyncio.CancelledError):
                        await target
                    assert rid not in owner.active
                finally:
                    await stop([target], [slow, owner])
    asyncio.run(scenario())
