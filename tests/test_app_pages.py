"""Smoke test: every Streamlit page must render without exceptions on an EMPTY database.

Pages should show a friendly `require_data(...)` message instead of crashing when a source is missing.
Feature PRs add their own tests that render the page against fixture data too.
"""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP_DIR = Path(__file__).parents[1] / "src" / "explore_spotify" / "app"
PAGES = [APP_DIR / "Home.py", *sorted((APP_DIR / "pages").glob("*.py"))]


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.name)
def test_page_renders_on_empty_db(page, db_file):
    at = AppTest.from_file(str(page), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
