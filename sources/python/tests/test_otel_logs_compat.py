"""The handler this package emits OTLP logs through, on every supported SDK.

OpenTelemetry 1.46 removed ``LoggingHandler`` from the SDK; ``_otel_logs``
supplies one on the stable logs API there and re-exports the SDK's own before
that. These tests hold on both sides, so they describe the contract rather than
either implementation.
"""

import logging
import warnings

import pytest

from tracing_skill_observability import _otel_logs
from tracing_skill_observability._otel_logs import (
    InMemoryLogExporter,
    LoggerProvider,
    LoggingHandler,
    SimpleLogRecordProcessor,
)


def _logger(name):
    exporter = InMemoryLogExporter()
    provider = LoggerProvider()
    provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))
    logger = logging.Logger(name)
    logger.addHandler(LoggingHandler(logger_provider=provider))
    return logger, exporter


def test_handler_exports_body_severity_and_extra_attributes():
    logger, exporter = _logger("compat-basic")

    logger.warning("disk %s", "full", extra={"job_id": "job-1"})

    record = exporter.get_finished_logs()[0].log_record
    assert record.body == "disk full"
    assert record.severity_text == "WARN"
    assert record.severity_number.name == "WARN"
    assert record.attributes["job_id"] == "job-1"
    assert "msg" not in record.attributes
    assert "args" not in record.attributes


def test_handler_records_exception_attributes():
    logger, exporter = _logger("compat-exception")

    try:
        raise ValueError("bad input")
    except ValueError:
        logger.exception("failed")

    attributes = exporter.get_finished_logs()[0].log_record.attributes
    assert attributes["exception.type"] == "ValueError"
    assert attributes["exception.message"] == "bad input"
    assert "ValueError: bad input" in attributes["exception.stacktrace"]


@pytest.mark.skipif(
    not _otel_logs.STABLE_LOGS, reason="the SDK supplies the handler before 1.46"
)
@pytest.mark.parametrize(
    ("levelno", "expected"),
    [
        (5, "UNSPECIFIED"),
        (10, "DEBUG"),
        (11, "DEBUG2"),
        (19, "DEBUG4"),
        (20, "INFO"),
        (30, "WARN"),
        (40, "ERROR"),
        (50, "FATAL"),
        (52, "FATAL3"),
        (53, "FATAL4"),
        (99, "FATAL4"),
    ],
)
def test_stable_handler_severity_mapping(levelno, expected):
    assert _otel_logs._severity_number(levelno).name == expected


@pytest.mark.skipif(
    not _otel_logs.STABLE_LOGS, reason="the SDK supplies the handler before 1.46"
)
def test_stable_handler_does_not_reenter_itself():
    emitted = []

    class ReentrantLogger:
        def emit(self, record):
            emitted.append(record)
            logger.error("logged while emitting")

    class ReentrantProvider:
        def get_logger(self, name):
            return ReentrantLogger()

    logger = logging.Logger("compat-reentrant")
    logger.addHandler(LoggingHandler(logger_provider=ReentrantProvider()))

    logger.info("outer")

    assert len(emitted) == 1


@pytest.mark.skipif(
    not _otel_logs.STABLE_LOGS, reason="the underscore modules are current before 1.46"
)
def test_package_import_touches_no_deprecated_opentelemetry_module():
    import importlib
    import sys

    saved = {
        name: sys.modules.pop(name)
        for name in list(sys.modules)
        if name.startswith("tracing_skill_observability")
        or name
        in {
            "opentelemetry._logs",
            "opentelemetry.sdk._logs",
            "opentelemetry.sdk._logs.export",
            "opentelemetry.exporter.otlp.proto.http._log_exporter",
        }
    }
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            importlib.import_module("tracing_skill_observability")
            importlib.import_module("tracing_skill_observability.logging")
    finally:
        for name in list(sys.modules):
            if name.startswith("tracing_skill_observability"):
                del sys.modules[name]
        sys.modules.update(saved)


def test_reporting_exporter_forwards_shutdown_budget_only_where_accepted():
    from tracing_skill_observability.logging import _StderrReportingExporter

    class TakesBudget:
        def shutdown(self, timeout_millis=30_000):
            self.seen = timeout_millis

    class TakesNothing:
        def shutdown(self):
            self.seen = "no-arguments"

    with_budget, without_budget = TakesBudget(), TakesNothing()

    _StderrReportingExporter(with_budget).shutdown(timeout_millis=250)
    _StderrReportingExporter(without_budget).shutdown(timeout_millis=250)
    assert with_budget.seen == 250
    assert without_budget.seen == "no-arguments"

    _StderrReportingExporter(with_budget).shutdown()
    assert with_budget.seen == 30_000


def test_configured_otlp_provider_shuts_down_cleanly():
    """The real batch processor and OTLP exporter, on whichever SDK is installed."""

    from tracing_skill_observability.logging import configure_logging

    logger = logging.Logger("compat-shutdown")
    provider = configure_logging(
        service_name="compat-shutdown",
        log_mode="otlp-only",
        otlp_endpoint="http://127.0.0.1:9",
        root_logger=logger,
    )

    provider.shutdown()
