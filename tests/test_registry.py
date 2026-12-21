"""Offline wiring tests: registry, download dispatch, and updater pickup."""

from urllib.parse import urlsplit

import pytest

from sites.downloads import DOWNLOADERS, can_download
from sites.kaixinman import Kaixinman
from sites.novgo import Novgo
from sites.pigmh import Pigmh
from sites.registry import SITE_CLASSES
from sites.uukan import Uukan


def test_registry_lists_every_source():
    assert set(SITE_CLASSES) == {Novgo, Uukan, Kaixinman, Pigmh}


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


@pytest.mark.db
def test_update_new_builds_every_registered_site():
    import update_new

    try:
        # The service builds its sites at startup, waiting for the database.
        built = update_new.build_sites()
        assert [type(site) for site in built] == SITE_CLASSES
    finally:
        # Shut the module-level pool down so pytest does not wait on its threads.
        update_new.pool.shutdown()
