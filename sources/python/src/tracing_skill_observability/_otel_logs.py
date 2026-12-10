"""The OpenTelemetry logs surface this package uses, on either side of 1.46.

OpenTelemetry Python 1.46 declared logs stable. It added ``opentelemetry.logs``
and ``opentelemetry.sdk.logs``, deprecated the underscore modules
(``opentelemetry.sdk._logs`` and friends), and removed ``LoggingHandler`` from
the SDK altogether: the class now lives only in the beta contrib distribution
``opentelemetry-instrumentation-logging``. Importing it from the SDK raises
``ImportError`` on 1.46 and later.

So this module picks one of two surfaces:

* 1.46 and later: the stable modules, plus a ``LoggingHandler`` defined here on
  nothing but the stable logs API. That keeps the package off the deprecated
  modules and off a beta dependency.
* earlier releases (the declared floor is 1.25): the SDK's own handler, exactly
  as before.

Everything else in the package, and its tests, import these names from here.
"""

from __future__ import annotations

import logging
import threading
import traceback
from contextvars import ContextVar
from typing import Any

try:
    from opentelemetry.logs import LogRecord as _OtelLogRecord
    from opentelemetry.logs import SeverityNumber as _SeverityNumber
    from opentelemetry.logs import get_logger_provider as _get_logger_provider
except ImportError:  # OpenTelemetry < 1.46: logs are not stable yet
    STABLE_LOGS = False

    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
    from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
    from opentelemetry.sdk._logs.export import (
        BatchLogRecordProcessor,
        SimpleLogRecordProcessor,
    )

    try:
        from opentelemetry.sdk._logs.export import (
            LogRecordExportResult as LogExportResult,
        )
    except ImportError:  # OpenTelemetry SDK 1.25 compatibility
        from opentelemetry.sdk._logs.export import LogExportResult

    try:
        from opentelemetry.sdk._logs.export import (
            InMemoryLogRecordExporter as InMemoryLogExporter,
        )
    except ImportError:  # OpenTelemetry SDK 1.25 compatibility
        from opentelemetry.sdk._logs.export import InMemoryLogExporter
else:
    STABLE_LOGS = True

    from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
    from opentelemetry.sdk.logs import LoggerProvider
    from opentelemetry.sdk.logs.export import (
        BatchLogRecordProcessor,
        SimpleLogRecordProcessor,
    )
    from opentelemetry.sdk.logs.export import (
        InMemoryLogRecordExporter as InMemoryLogExporter,
    )
    from opentelemetry.sdk.logs.export import LogRecordExportResult as LogExportResult

    # Attributes of a stdlib LogRecord that are not caller-supplied ``extra``.
    _STDLIB_RECORD_ATTRS = frozenset(
        vars(logging.LogRecord("", logging.NOTSET, "", 0, "", (), None))
    ) | {"asctime", "message", "taskName"}

    # https://opentelemetry.io/docs/specs/otel/logs/data-model/#displaying-severity
    _SEVERITY_TEXT = {"WARNING": "WARN", "CRITICAL": "FATAL"}

    def _severity_number(levelno: int) -> Any:
        """Map a stdlib level to an OTel severity number.

        Each stdlib decade (DEBUG 10, INFO 20, WARNING 30, ERROR 40,
        CRITICAL 50) owns four OTel numbers; levels between decades step
        through them and saturate at the fourth.
        """

        if levelno < logging.DEBUG:
            return _SeverityNumber.UNSPECIFIED
        decade = min(levelno // 10, 5)
        step = 3 if levelno >= 53 else min(levelno % 10, 3)
        return _SeverityNumber(_SeverityNumber.DEBUG.value + 4 * (decade - 1) + step)

    class LoggingHandler(logging.Handler):
        """Send stdlib logging records to an OpenTelemetry ``LoggerProvider``.

        The body is the formatter's output when a formatter is set, otherwise
        the rendered message. Caller-supplied ``extra`` fields and exception
        details become attributes. Trace correlation comes from the current
        context, which the API record reads when it is constructed.
        """

        # A record emitted while this handler is already emitting on the same
        # context would recurse: the SDK logs its own warnings (an attribute it
        # had to drop, say) through stdlib logging, which may route back here.
        _emitting: ContextVar[bool] = ContextVar(
            "tracing_skill_observability_emitting", default=False
        )

        def __init__(
            self,
            level: int = logging.NOTSET,
            logger_provider: Any = None,
        ) -> None:
            super().__init__(level=level)
            self._logger_provider = logger_provider or _get_logger_provider()

        @staticmethod
        def _get_attributes(record: logging.LogRecord) -> dict[str, Any]:
            attributes = {
                key: value
                for key, value in vars(record).items()
                if key not in _STDLIB_RECORD_ATTRS
            }
            if record.exc_info:
                exc_type, exc_value, exc_traceback = record.exc_info
                if exc_type is not None:
                    attributes["exception.type"] = exc_type.__name__
                if exc_value is not None and exc_value.args:
                    attributes["exception.message"] = str(exc_value.args[0])
                if exc_traceback is not None:
                    attributes["exception.stacktrace"] = "".join(
                        traceback.format_exception(*record.exc_info)
                    )
            return attributes

        def _translate(self, record: logging.LogRecord) -> Any:
            return _OtelLogRecord(
                timestamp=int(record.created * 1e9),
                severity_text=_SEVERITY_TEXT.get(record.levelname, record.levelname),
                severity_number=_severity_number(record.levelno),
                body=self.format(record) if self.formatter else record.getMessage(),
                attributes=self._get_attributes(record),
            )

        def emit(self, record: logging.LogRecord) -> None:
            if self._emitting.get():
                return
            token = self._emitting.set(True)
            try:
                self._logger_provider.get_logger(record.name).emit(
                    self._translate(record)
                )
            except Exception:
                self.handleError(record)
            finally:
                self._emitting.reset(token)

        def flush(self) -> None:
            force_flush = getattr(self._logger_provider, "force_flush", None)
            if callable(force_flush):
                # Off-thread, as the SDK's handler did: logging.shutdown() calls
                # this at interpreter exit and must not block on an exporter.
                threading.Thread(target=force_flush, daemon=True).start()


__all__ = [
    "STABLE_LOGS",
    "BatchLogRecordProcessor",
    "InMemoryLogExporter",
    "LogExportResult",
    "LoggerProvider",
    "LoggingHandler",
    "OTLPLogExporter",
    "SimpleLogRecordProcessor",
]
