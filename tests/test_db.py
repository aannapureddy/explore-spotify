from explore_spotify import db


def test_schema_is_idempotent(con):
    db.apply_schema(con)
    db.apply_schema(con)
    assert db.table_exists(con, "tracks")
    assert db.row_count(con, "countries") > 70


def test_every_table_is_registered(con):
    """Every base table must declare a privacy level - the site export relies on it."""
    tables = {
        r[0]
        for r in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_type = 'BASE TABLE'"
        ).fetchall()
    }
    registered = set(db.table_visibility(con))
    assert tables <= registered, f"unregistered tables: {sorted(tables - registered)}"


def test_every_view_is_registered(con):
    views = {
        r[0]
        for r in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_type = 'VIEW'"
        ).fetchall()
    }
    assert views <= set(db.table_visibility(con)), (
        f"unregistered views: {sorted(views - set(db.table_visibility(con)))}"
    )


def test_countries_have_iso3_except_global(con):
    missing = con.execute("SELECT iso2 FROM countries WHERE iso3 IS NULL").fetchall()
    assert missing == [("global",)]
    assert con.execute("SELECT name FROM countries WHERE list_contains(aliases, 'Czechia')").fetchone() == (
        "Czech Republic",
    )


def test_norm_text_and_artist_key(con):
    assert con.execute("SELECT norm_text('  Beyoncé — Halo! ')").fetchone()[0] == "beyonce halo"
    assert con.execute("SELECT artist_key('Bad Bunny')").fetchone()[0] == "name:bad bunny"


def test_register_table_validates(con):
    import pytest

    with pytest.raises(ValueError):
        db.register_table(con, "x", "secret", "core")
