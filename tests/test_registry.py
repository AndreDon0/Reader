"""Offline wiring tests: registry, download dispatch, and updater pickup."""

from urllib.parse import urlsplit

from sites.downloads import DOWNLOADERS, can_download
from sites.novgo import Novgo
from sites.pigmh import Pigmh
from sites.registry import SITE_CLASSES
from sites.uukan import Uukan


def test_registry_lists_every_source():
    assert set(SITE_CLASSES) == {Novgo, Pigmh, Uukan}


def test_site_names_are_unique_and_fit_the_column():
    names = [site.name for site in SITE_CLASSES]
    assert len(names) == len(set(names))
    assert all(len(name) <= 20 for name in names)


def test_every_source_is_downloadable():
    for site in SITE_CLASSES:
        assert can_download(site), f"{site.name} has no download wiring"


def test_downloaders_point_back_to_their_source():
    for site in SITE_CLASSES:
        host = urlsplit(site.url).hostname
        assert DOWNLOADERS.get(host) is site, f"{host} does not map to {site.name}"


def test_update_new_builds_every_registered_site():
    import update_new

    try:
        assert [type(site) for site in update_new.sites] == SITE_CLASSES
    finally:
        # The module-level PriorityPool keeps non-daemon worker threads alive.
        update_new.pool.shutdown()
