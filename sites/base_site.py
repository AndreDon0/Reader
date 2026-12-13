import logging
from datetime import datetime, timezone
from time import sleep
from urllib.parse import urljoin

from sqlalchemy.orm import Session, sessionmaker
from models import Site, Language, SiteCheck

from utils.custom_request import request
from utils.db import get_or_create

logger = logging.getLogger(__name__)


class BaseSite:
    name = "not a site"
    url = ""
    language = Language.ENGLISH
    # Extension for cached chapter files: "" for plain text, ".cbz" for comic archives.
    chapter_suffix = ""
    # Fetch pages directly instead of through the VPN pool.
    direct = False
    # Path probed by is_up() instead of the homepage, for sites whose
    # homepage is WAF-blocked from this host.
    health_path = ""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory

        with self.session_factory.begin() as session:
            site = get_or_create(
                session,
                Site,
                defaults={"name": self.name},
                url=self.url,
            )

            self.id_site = site.id_site

    def is_up(self) -> bool:
        # The sites answer intermittently with connection errors and single
        # probes flap, so try a few times before declaring the site down.
        up = False
        probe = urljoin(self.url, self.health_path) if self.health_path else self.url
        for attempt in range(1, 4):
            response = request(probe, timeout=10, direct=self.direct)
            up = response is not None and response.status_code == 200
            if response is not None:
                response.close()
            if up:
                break
            if attempt < 3:
                sleep(2 * attempt)

        # SiteCheck is an append-only trail (checked_at is part of the PK):
        # record a fresh row per check instead of matching the stale first one.
        with self.session_factory.begin() as session:
            session.add(SiteCheck(id_site=self.id_site, is_up=up, checked_at=datetime.now(timezone.utc)))
        return up
    
    # Get new titles
    def new(self) -> list[str]:
        logger.warning("New is not implemented for %s", self.name)
        return []

    # Search books on site by title
    def search(self, title: str) -> list[str]:
        logger.warning("Search is not implemented for %s", self.name)
        return []

    def catalog(self) -> list[str]:
        logger.warning("Catalog is not implemented for %s", self.name)
        return []

    # Process catalog of site
    def process_catalog(self) -> None:
        logger.warning("Catalog processing is not implemented for %s", self.name)

    # Process book by url
    def process_book(self, book_url: str) -> None:
        logger.warning("Book processing is not implemented for %s", self.name)

    # Process chapter by url
    def process_chapter(self, chapter_url: str) -> None:
        logger.warning("Chapter processing is not implemented for %s", self.name)
