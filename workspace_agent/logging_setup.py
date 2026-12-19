import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_FILE = Path(__file__).resolve().parent.parent / "agent.log"


def setup_logging() -> None:
    """Send the agent's logs to the terminal and to agent.log (kept under 1 MB, 3 old files)."""
    logger = logging.getLogger("workspace_agent")
    # Streamlit re-runs app.py on every click, so handlers are added only once.
    if any(isinstance(handler, RotatingFileHandler) for handler in logger.handlers):
        return

    logger.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler = RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    for handler in (logging.StreamHandler(), file_handler):
        handler.setFormatter(formatter)
        logger.addHandler(handler)
