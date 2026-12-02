# Rust consumers

tracing-skill publishes no Rust crate. A Rust consumer works the way a JVM
consumer does: it implements the same wire and lifecycle contract with the
native SDK (`opentelemetry`, `opentelemetry_sdk`, `opentelemetry-otlp`) and does
not embed Python. Treat this page as a contract, not an API. A consumer that
meets every clause below interoperates with the Python and JVM consumers, and
`monitoring trace <id>` finds its signals.

The first Rust consumer is `meta-harness` (crate `mh-telemetry`,
`github:haydenrear/meta-harness`). It is the reference implementation for the
clauses below and its `metaHarnessTelemetry` test graph asserts them.

## Dependencies

- Pin one OpenTelemetry release family (all `opentelemetry*` crates on the same
  minor) and commit `Cargo.lock`.
- Export over OTLP/HTTP protobuf (`opentelemetry-otlp` features `http-proto`,
  `trace`, `metrics`, `logs`). The shared monitoring cluster's gateway accepts
  that on `:4318`.
- With `reqwest-blocking-client`, build the providers **before** any async
  runtime starts. The exporters run their blocking client on their own threads,
  and building one inside a Tokio runtime panics.

## Endpoint and resource

- Read `OTEL_EXPORTER_OTLP_ENDPOINT` and the per-signal variables. When none is
  set, use `http://localhost:4318` (a host process). In a pod, the chart injects
  the variable, so configure nothing.
- `service.name` defaults to the program's own name and `OTEL_SERVICE_NAME`
  overrides it. Set `service.version`.
- Honour `OTEL_SDK_DISABLED=true`: export nothing, but **keep propagating**
  (clauses 1 and 4 still hold).

## 1. W3C propagation in

- Extract `traceparent`/`tracestate` with `TraceContextPropagator` from every
  inbound request that starts bounded work.
- An absent or invalid header **never fails** the request. The process's own
  `TRACEPARENT`/`TRACESTATE` environment is the fallback, because a runner that
  starts the process may have put them there. Without either, start a root.
- Expose the trace id while the operation is active, as a lowercase 32-hex
  value. An HTTP server should answer it as a response header (meta-harness uses
  `x-trace-id`). That value is the handle an agent passes to `monitoring trace`.
- Rust has no implicit cross-task context. Run the handler future inside the
  context (`opentelemetry::context::FutureExt::with_context`). For work that
  continues in other tasks, keep the context per unit of work (for example, per
  execution id) and pass it on explicitly. A spawned task otherwise starts an
  unrelated root.

## 2. Spans, logs and metrics for lifecycle points

- **Spans** follow the Python rules: each represents bounded work under one
  second. A request that can run for minutes (an agent turn, for example) does
  not get a request-long span. Give it a short anchor span when accepted, plus
  a short span per lifecycle point.
- **Logs**: one structured record per lifecycle point, emitted while that
  point's span context is current, so the exported record carries `trace_id` and
  `span_id`. With `opentelemetry-appender-tracing`, the SDK fills the record's
  trace context from `Context::current()`. Attaching the context
  (`cx.attach()`) around the `tracing` event is enough; you do not need a
  `tracing-opentelemetry` span bridge. A native process exports logs over OTLP.
  It may also keep a human stderr copy, and should repeat `trace_id`/`span_id`
  as fields there.
- Filter the exporter stack's own events (`opentelemetry*`, `hyper`, `reqwest`,
  `h2`, `tower`) out of the OTLP log layer. Otherwise a collector that is down
  makes its errors feed back into the export queue.
- **Metrics** use bounded labels only: a closed set of kinds and enum-valued
  details, never ids.

## 3. Trace-correlation counter

- Counter `tracing_observability.trace_correlation`, unit `{operation}`, with
  exactly one attribute: `trace_id` (lowercase 32-hex). Prometheus sees it as
  `tracing_observability_trace_correlation_total`, which the monitoring CLI
  queries. It is the **only** instrument allowed a `trace_id` label.
- Record it once per bounded operation (for example, once per inbound request),
  not once per lifecycle point.
- A long-lived process applies an explicit process-lifetime policy, the
  equivalent of `configure_trace_correlation(sampled_only=True, max_traces=N)`:
  admit at most N distinct trace ids, keep admitting ones already admitted, and
  skip unsampled parents. Record every decision on
  `tracing_observability.trace_correlation_decisions{decision}` with
  `selected`, `unsampled`, `budget_exhausted`, `invalid_context`, `disabled` or
  `error`.

## 4. W3C propagation out, into child processes

- When the operation spawns a process, inject its context into the child's
  environment as `TRACEPARENT`/`TRACESTATE`, at the lowest precedence:
  configuration that sets either variable explicitly wins.
- Inject at the spawn site, from the context current in the task that spawns.
  Do not route it through a request-options struct that other code reads for
  other purposes.
- Provide **observable proof** that the context arrived. A claim by the parent
  is not proof. A test fixture child should report the `TRACEPARENT` it
  received, and a test should compare that value with the caller's trace id.

## 5. Fail-open with bounded flushes

- If an exporter cannot be built, export of that signal is off. Startup still
  succeeds.
- A collector that is down, slow or refusing costs a background thread, never a
  request: batch processors, a short export timeout (meta-harness uses 3 s
  unless `OTEL_EXPORTER_OTLP_TIMEOUT` is set), and dropping on overflow.
- Do not log one error per failed export batch. Say once that the collector is
  unreachable (a startup connect probe is enough). Let the user re-enable the
  SDK's own events through `RUST_LOG`.
- Bound every flush: `shutdown_with_timeout` for traces and logs, and a thread
  joined with a timeout around the meter provider, whose `shutdown_with_timeout`
  ignores its argument in 0.33. Report a failed flush separately, and never let
  it change an otherwise successful result.
- Flush on the signals that actually end the process. If SIGTERM terminates it,
  handle SIGTERM: flush (bounded), then exit with 143. That way the last
  operation before a pod eviction still reaches the monitoring cluster.

## Verifying a consumer

1. Use a stand-in OTLP/HTTP collector, which is a local HTTP server that
   records each POST. Assert that the trace id's 16 raw bytes appear in
   `/v1/traces` and `/v1/logs`, and that the correlation counter's name and the
   hex trace id appear in `/v1/metrics`. Also assert bounded stop times with the
   collector up and with it unreachable. This needs no credentials and no
   cluster.
2. Live: send one request with a known `traceparent`. After one metric export
   interval, `monitoring trace <trace-id> --require all` must report spans, logs
   and metrics.
