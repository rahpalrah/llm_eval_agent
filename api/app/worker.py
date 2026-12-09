"""`python -m app.worker`: job loop plus cron scheduler (l6.advisor nightly, l6.learner daily, l6.watch weekly)."""

import logging
import signal
import time

from app.services import jobs, sampler

log = logging.getLogger("evalplane.worker")
POLL_S = 1.0
CRON_EVERY_S = 60.0
SAMPLE_EVERY_S = 5.0
_stop = False


def _handle(signum, _frame):
    global _stop
    _stop = True


def tick(last: dict, now: float) -> None:
    if now - last.get("cron", 0) >= CRON_EVERY_S:
        last["cron"] = now
        try:
            jobs.schedule_cron()
        except Exception:  # noqa: BLE001
            log.exception("cron scheduling failed")
    if now - last.get("sample", 0) >= SAMPLE_EVERY_S:
        last["sample"] = now
        try:
            sampler.process_new_traces()
        except Exception:  # noqa: BLE001
            log.exception("online sampling failed")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)
    wid = jobs.worker_id()
    log.info("worker %s started", wid)
    last: dict = {}
    while not _stop:
        tick(last, time.monotonic())
        if not jobs.process_one(wid):
            time.sleep(POLL_S)
    log.info("worker stopped")


if __name__ == "__main__":
    main()
