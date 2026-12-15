"""Entry point: python -m payledger.worker"""

from __future__ import annotations

import signal
import threading

from prometheus_client import start_http_server

from payledger.config import get_settings
from payledger.db import make_engine
from payledger.observability.logging import configure_logging
from payledger.worker.runner import run_forever


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    engine = make_engine(settings.database_url, pool_size=2, max_overflow=2)
    start_http_server(settings.worker_metrics_port)

    stop = threading.Event()
    # Graceful shutdown: finish the current job, then exit (Docker/ECS send SIGTERM).
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    run_forever(engine, settings, stop)


if __name__ == "__main__":
    main()
