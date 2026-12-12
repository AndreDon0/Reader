import logging
import time

from database import SessionLocal
from sites.base_site import BaseSite
from sites.downloads import cache_enabled_books
from sites.registry import SITE_CLASSES
from utils.custom_request import check_vpn_pool, close_vpn_pools
from utils.logging_config import configure_logging
from utils.pool import PriorityPool

logger = logging.getLogger(__name__)

INTERVAL = 300
DB_RETRY_SECONDS = 10
pool = PriorityPool()
sites: list[BaseSite] = []
download_job = None

def build_sites(session_factory=SessionLocal, retry_seconds: float = DB_RETRY_SECONDS) -> list[BaseSite]:
    """Build every registered site, waiting for the database at boot.

    After a reboot Postgres may still be starting. Crashing here used to
    leave a half-alive process behind (the pool's threads outlive the main
    thread), so the service looked active while nothing was polled. Wait and
    retry instead; log the exception type, never the connection string.
    """
    while True:
        try:
            return [site(session_factory) for site in SITE_CLASSES]
        except Exception as exc:
            logger.error(
                "Database unavailable (%s); retrying in %s seconds",
                type(exc).__name__, retry_seconds,
            )
            time.sleep(retry_seconds)

def process_site(site: BaseSite) -> None:
    if site.is_up():
        new = site.new()
        for book_url in new:
            pool.submit(site.process_book, book_url)


def iter() -> None:
    global download_job
    start_time = time.time()
    check_vpn_pool(probe_url="https://github.com/")

    for site in sites:
        try:
            process_site(site)
        except Exception:
            logger.exception("Could not poll %s", site.name)

    if download_job is None or download_job.done():
        if download_job is not None and (error := download_job.exception()) is not None:
            logger.error("Chapter download sweep failed", exc_info=error)
        download_job = pool.submit(cache_enabled_books, priority=20)

    sleep_time = INTERVAL - (time.time() - start_time)
    if sleep_time < 0:
        logger.error("Can't keep up! Behind by %.1f seconds", sleep_time)
    else:
        time.sleep(sleep_time)


def main() -> None:
    global sites
    configure_logging()
    logger.info("Polling each site every %s seconds", INTERVAL)
    sites = build_sites()

    try:
        while True:
            iter()
            logging.info("Going to next iteration. Borrowed tasks count %d", pool.pending)
    finally:
        pool.shutdown()
        close_vpn_pools()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        logger.info("Stopped")
