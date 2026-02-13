"""
Infrastructure: Logging Setup
==============================

WHY structured logging?

Traditional logging:
    logger.info("Gateway started on port 18789")

Structured logging:
    logger.info("gateway_started", port=18789, host="127.0.0.1")

The structured version outputs JSON:
    {"event": "gateway_started", "port": 18789, "host": "127.0.0.1", "timestamp": "2026-02-12T21:00:00Z"}

Benefits:
1. Machine-parseable — you can search logs with `jq '.port == 18789'`
2. Structured context — each log line has typed key-value pairs
3. Consistent format — no more "Started on" vs "Listening at" variations
4. Performance — structlog is faster than stdlib logging

WHAT is a "subsystem logger"?
Each module (gateway, agent, channels) gets its own logger with a
"subsystem" tag, so you can filter logs:
    {"subsystem": "gateway", "event": "client_connected", ...}
    {"subsystem": "agent",   "event": "llm_request_sent", ...}

This is exactly what OpenClaw does in `src/logger.ts`:
    const log = createSubsystemLogger("gateway");
"""

from __future__ import annotations

import logging
import sys

import structlog


def setup_logging(verbose: bool = False, json_output: bool = False) -> None:
    """
    Configure structured logging for the entire application.

    Args:
        verbose: If True, show DEBUG level logs. Otherwise INFO+.
        json_output: If True, output as JSON (for production/piping).
                     If False, output as colorful human-readable text.
    """
    log_level = logging.DEBUG if verbose else logging.INFO

    # Choose renderer based on output format.
    if json_output:
        # Production: JSON output for log aggregation tools
        renderer = structlog.processors.JSONRenderer()
    else:
        # Development: Colorful, human-readable output
        renderer = structlog.dev.ConsoleRenderer(
            colors=sys.stderr.isatty(),
        )

    structlog.configure(
        processors=[
            # Filter by log level first (don't waste time processing filtered logs)
            structlog.stdlib.filter_by_level,
            # Add log level as a string (INFO, DEBUG, etc.)
            structlog.stdlib.add_log_level,
            # Add a timestamp
            structlog.processors.TimeStamper(fmt="iso"),
            # If there's an exception, format the traceback
            structlog.processors.format_exc_info,
            # Add caller info (which file/function generated the log)
            structlog.processors.CallsiteParameterAdder(
                parameters=[
                    structlog.processors.CallsiteParameter.MODULE,
                    structlog.processors.CallsiteParameter.FUNC_NAME,
                ]
            ),
            # Final step: wrap for stdlib formatter
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    # Configure Python's stdlib logging to use structlog's formatter
    formatter = structlog.stdlib.ProcessorFormatter(
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
        ],
    )

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(log_level)

    # Quiet noisy third-party loggers
    logging.getLogger("uvicorn").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def get_logger(subsystem: str) -> structlog.stdlib.BoundLogger:
    """
    Create a logger for a specific subsystem.

    Usage:
        from openclaw.infra.logging_config import get_logger
        log = get_logger("gateway")

        log.info("server_started", port=18789)
        log.debug("client_connected", client_id="abc123")
        log.error("connection_failed", error="timeout")

    This mirrors OpenClaw's TypeScript pattern:
        const log = createSubsystemLogger("gateway");
    """
    return structlog.get_logger(subsystem=subsystem)
