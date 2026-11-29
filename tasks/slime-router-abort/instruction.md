# Request-scoped cleanup for rollout generation

The supplied workspace contains a reduced, unmodified source snapshot of a rollout
adapter and its Python dependencies. Work in `slime/agent/adapters/common.py`.
Only that file may be changed; do not add dependencies or require external services.
The installed environment has Python, aiohttp, HTTPX, CPU PyTorch, and pytest.

`call_sglang_generate` sends a generation to an SGLang-compatible URL. In routed
deployments, cancelling the client currently leaves the owning backend's generation
running. This wastes its scheduler capacity and lets retries overlap with abandoned
work. Repair cleanup for cancellation, read timeout, and other aiohttp client errors
without changing successful output parsing or public function signatures.

The deployment contracts are:

- A router serves `POST /generate` and `GET /workers`, but does not implement
  `POST /abort_request`. Its worker directory is a JSON object containing `workers`,
  a list of entries with a `url` field. The request can belong to any listed worker;
  no ownership hint is available to the client. Worker URLs may have trailing slashes.
- A worker implements `POST /abort_request`. A JSON payload `{"rid": "..."}`
  releases that request if present; unknown request IDs are harmless. Its unrelated
  requests must remain live. The global `abort_all` option must never be used.
- A direct worker deployment answers `GET /workers` with HTTP 404. It must retain
  request-scoped cleanup support.
- Cleanup must preserve the original cancellation/client exception. Failure to
  discover workers, malformed directory entries, a disconnected backend, or a
  failed abort response must not replace that exception. Ignore unusable worker
  entries. If discovery returns invalid top-level JSON or a non-404 failure, make
  cleanup best-effort rather than inventing an ownership destination.
- A slow or failed backend must not prevent reachable peers from promptly receiving
  cleanup. Dispatch worker aborts concurrently, with bounded network timeouts (at
  most five seconds per HTTP request). Finish best-effort cleanup before re-raising.
- Successful generations must not be aborted. Preserve request IDs, routing-key
  headers, sampling/context-budget behavior, returned tokens, and log probabilities.

This is a CPU HTTP component task. Verification uses real loopback HTTP servers and
request lifecycles, with protocol fixtures representing the router and workers. It
does not run an SGLang inference engine, GPU scheduler, or a complete training job.
