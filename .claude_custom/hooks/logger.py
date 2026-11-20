"""Shared logger: each hook writes to <name>.log, rotated by size.

Logs live next to the hooks, or in $CLAUDE_CONFIG_DIR/logs/hooks when Claude
Code runs with a separate config dir (claude-profile), so profiles don't mix.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
from typing import Generator

LOG_LEVEL = os.environ.get("HOOKS_LOG_LEVEL", "INFO").upper()
# Each <name>.log rolls over at LOG_MAX_BYTES, keeping LOG_BACKUPS old files (<name>.log.1, ...).
LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUPS = 3

# The model currently answering, tagged onto every log line while set.
_current_model: ContextVar[str] = ContextVar("current_model", default="")


@contextmanager
def model_context(model: str) -> Generator[None, None, None]:
    """Tag every log line written inside this block with `[model]`."""
    token = _current_model.set(model)
    try:
        yield
    finally:
        _current_model.reset(token)


def log_dir() -> Path:
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
    if not config_dir:
        return Path(__file__).parent
    path = Path(config_dir) / "logs" / "hooks"
    path.mkdir(parents=True, exist_ok=True)
    return path


class _ModelTagFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        model = _current_model.get()
        record.model_tag = f" [{model}]" if model else ""
        return True


def get_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger  # already configured

    # Ensure level is valid
    level = getattr(logging, LOG_LEVEL, logging.INFO)
    logger.setLevel(level)

    fmt = logging.Formatter(
        "%(asctime)s [%(name)s] [%(filename)s:%(lineno)d] %(levelname)s%(model_tag)s %(message)s"
    )

    try:
        log_file = log_dir() / f"{name}.log"
        handler: logging.Handler = RotatingFileHandler(
            log_file, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
        )
        error = None
    except Exception as e:
        # Fallback to stream handler if file is not writable
        handler = logging.StreamHandler()
        error = e
    handler.setFormatter(fmt)
    handler.addFilter(_ModelTagFilter())
    logger.addHandler(handler)
    if error:
        logger.error(f"Failed to set up FileHandler: {error}. Falling back to StreamHandler.")

    return logger
