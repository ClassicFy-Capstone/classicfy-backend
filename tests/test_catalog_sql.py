"""Real SQL checks against an isolated, disposable PostgreSQL database.

Set CLASSICFY_TEST_DATABASE_URL to a local test database before running. These
tests create the four catalog tables from the checked-in initial migration.
"""

import os
import re
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from classicfy_backend.config import Settings
from classicfy_backend.db import DatabaseQueryError, read_connection
from classicfy_backend.main import app
from conftest import AUTH_HEADERS, later_migrations


@pytest.fixture
def sql_client(mock_auth):
    url = os.environ.get("CLASSICFY_TEST_DATABASE_URL")
    if not url:
        pytest.skip("isolated CLASSICFY_TEST_DATABASE_URL not configured")
    parsed = urlparse(url)
    if parsed.hostname not in ("localhost", "127.0.0.1") or not parsed.path.endswith("_test"):
        pytest.fail("SQL tests require a loopback-only disposable *_test database")
    previous = os.environ.get("CLASSICFY_DATABASE_URL")
    os.environ["CLASSICFY_DATABASE_URL"] = url
    migration = (Path(__file__).resolve().parents[1] / "supabase/migrations"
                 / "20261126000000_initial_schema.sql").read_text()
    catalog_tables = re.findall(
        r"CREATE TABLE public\.(?:composer|artist|composition|performance) \(.*?^\);",
        migration,
        flags=re.DOTALL | re.MULTILINE,
    )
    assert len(catalog_tables) == 4
    with psycopg.connect(url, row_factory=dict_row) as connection:
        connection.execute("CREATE SCHEMA IF NOT EXISTS extensions")
        connection.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions")
        for statement in catalog_tables:
            connection.execute(statement)
        for later in later_migrations():  # performance feature columns
            connection.execute(later)
        cursor = connection.cursor()
        cursor.executemany('INSERT INTO public.composer VALUES (%s, %s)', [
            ("co1", "Chopin"), ("co2", "Bach")])
        cursor.executemany('INSERT INTO public.artist VALUES (%s, %s)', [
            ("a1", "Ashkenazy"), ("a2", "Richter")])
        cursor.executemany('INSERT INTO public.composition VALUES (%s, %s, %s, %s)', [
            ("c1", "Ballade No. 1", "romantic_impressionist", "co1"),
            ("c2", "100% Moon_!", "romantic_impressionist", "co1"),
            ("c3", "Prelude", "baroque", "co2"),
            ("c4", "Empty", "baroque", "co2"),
            ("c5", "Ballade No. 2", "romantic_impressionist", "co1")])
        cursor.executemany('''INSERT INTO public.performance
            ("performanceID", "sourcePerformanceID", "clipStartSeconds",
            "clipEndSeconds", "fullDurationSeconds", "compositionID", "artistID",
            "eraGroup", "albumName", "relativeBinary", "relativeValue", "youtubeVideoID")
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)''', [
            ("r2", "s2", Decimal("2.2"), Decimal("6.2"), 50.0, "c1", "a2",
             "romantic_impressionist", None, [-1, 1, 0, 1, -1], [-3.2, 2.1, 0.0, 1.4, -0.05], "video2"),
            ("r1", "s1", Decimal("1.2"), Decimal("5.2"), 40.0, "c1", "a1",
             "romantic_impressionist", None, [-1, 1, 0, 1, -1], [-3.2, 2.1, 0.0, 1.4, -0.05], "video1"),
            ("r3", "s3", None, None, None, "c2", "a1",
             "romantic_impressionist", None, None, None, None),
            ("r4", "s4", None, None, None, "c3", "a1", "baroque", None, None, None, None),
            ("r5", "s5", None, None, None, "c5", "a1", "romantic_impressionist", None, None, None, None),
            ("r0", "s0", None, None, None, "c1", "a1", "romantic_impressionist", None, None, None, None),
        ])
    yield TestClient(app, headers=AUTH_HEADERS)
    try:
        with psycopg.connect(url) as connection:
            for table in ("performance", "composition", "artist", "composer"):
                connection.execute(f"DROP TABLE public.{table}")
    finally:
        if previous is None:
            os.environ.pop("CLASSICFY_DATABASE_URL", None)
        else:
            os.environ["CLASSICFY_DATABASE_URL"] = previous


def test_sql_search_filter_order_pagination(sql_client):
    response = sql_client.get("/api/v1/compositions", params={"q": "  CHOPIN  ", "limit": 1, "offset": 1})
    assert response.status_code == 200
    assert response.json()["total"] == 3
    assert response.json()["items"][0]["compositionID"] == "c1"
    last_page = sql_client.get("/api/v1/compositions", params={"q": "Chopin", "limit": 1, "offset": 3})
    assert last_page.json()["total"] == 3 and last_page.json()["items"] == []
    all_items = sql_client.get("/api/v1/compositions", params={"limit": 100}).json()
    assert all_items["total"] == 4
    assert len({item["compositionID"] for item in all_items["items"]}) == 4
    assert "c4" not in {item["compositionID"] for item in all_items["items"]}
    assert sql_client.get("/api/v1/compositions", params={"q": "ballade"}).json()["total"] == 2
    assert sql_client.get("/api/v1/compositions", params={"q": "Chopin", "eraGroup": "baroque"}).json()["total"] == 0
    assert sql_client.get("/api/v1/compositions", params={"eraGroup": "baroque"}).json()["total"] == 1
    assert sql_client.get("/api/v1/compositions", params={"q": "none"}).json()["total"] == 0
    assert sql_client.get("/api/v1/compositions", params={"q": ""}).json()["total"] == 4
    assert sql_client.get("/api/v1/compositions", params={"q": "  "}).json()["total"] == 4
    assert sql_client.get("/api/v1/compositions", params={"q": "%"}).json()["items"][0]["compositionID"] == "c2"
    assert sql_client.get("/api/v1/compositions", params={"q": "_"}).json()["total"] == 1
    assert sql_client.get("/api/v1/compositions", params={"q": "!"}).json()["total"] == 1
    assert sql_client.get("/api/v1/compositions", params={"q": "' OR 1=1 --"}).json()["total"] == 0


def test_sql_search_relevance_order(sql_client):
    url = os.environ["CLASSICFY_TEST_DATABASE_URL"]
    odd = "Odd (a) [b] {c} *d? ^e$ |f+ \\g"
    with psycopg.connect(url) as connection:
        cursor = connection.cursor()
        cursor.executemany('INSERT INTO public.composer VALUES (%s, %s)', [
            ("co3", "Wolfgang Amadeus Mozart"), ("co4", "Modest Mussorgsky"), ("co5", "Maurice Ravel")])
        cursor.executemany('INSERT INTO public.composition VALUES (%s, %s, %s, %s)', [
            ("m1", "Mozart: Piano Sonata No. 17", "classical_transition", "co3"),
            ("m2", "Fantasia in C Minor", "classical_transition", "co3"),
            ("m3", "Pictures at an Exhibition", "romantic_impressionist", "co4"),
            ("m4", "Miroirs", "romantic_impressionist", "co5"),
            ("m5", "Gaspard de la nuit, M.55", "romantic_impressionist", "co5"),
            ("m6", "Sonatine", "romantic_impressionist", "co5"),
            ("m7", "Hammerklavier", "baroque", "co2"),
            ("m8", odd, "baroque", "co2")])
        cursor.executemany('''INSERT INTO public.performance ("performanceID", "sourcePerformanceID",
            "compositionID", "artistID", "eraGroup") VALUES (%s, %s, %s, %s, %s)''', [
            (f"p{work}", f"s{work}", work, "a1", era) for work, era in [
                ("m1", "classical_transition"), ("m2", "classical_transition"),
                ("m3", "romantic_impressionist"), ("m4", "romantic_impressionist"),
                ("m5", "romantic_impressionist"), ("m6", "romantic_impressionist"),
                ("m7", "baroque"), ("m8", "baroque")]])

    def ids(q, limit=100, offset=0):
        response = sql_client.get("/api/v1/compositions", params={"q": q, "limit": limit, "offset": offset})
        assert response.status_code == 200
        return [item["compositionID"] for item in response.json()["items"]], response.json()["total"]

    # 2 display name "Mozart"/"Mussorgsky" (display name, then title without the "Mozart:" prefix),
    # 4 title prefix, 5 word start ("Maurice", "Moon"), 6 inside a word ("Hammerklavier").
    expected = ["m2", "m1", "m3", "m4", "c2", "m5", "m6", "m7"]
    assert ids("m") == (expected, 8)
    assert ids("  M  ") == (expected, 8)
    # Pages of the same query neither repeat nor skip a work.
    pages = [ids("m", limit=3, offset=offset)[0] for offset in (0, 3, 6, 9)]
    assert pages[3] == [] and sum(pages, []) == expected
    # 1 display name; the prefixed title ranks by its work title ("piano sonata").
    assert ids("MOZART") == (["m2", "m1"], 2)
    assert ids("piano sonata") == (["m1"], 1)
    assert ids("Miroirs") == (["m4"], 1)
    # Composers outside the mapping keep their full name as the display name.
    assert ids("chopin") == (["c2", "c1", "c5"], 3)
    # Regex and LIKE metacharacters stay plain text; totals match the unchanged filter.
    assert ids(".") == (["c1", "c5", "m1", "m5"], 4)
    assert ids("%") == (["c2"], 1)
    for text in ("(", "[", "{", "*", "?", "^", "$", "|", "+", "\\", odd):
        assert ids(text) == (["m8"], 1)
    assert ids("zzqx") == ([], 0)
    # Without q the existing order (full composer name, title, ID) is unchanged.
    assert ids("") == (["m7", "m8", "c3", "c2", "c1", "c5", "m5", "m4", "m6", "m3", "m2", "m1"], 12)


def test_sql_search_catalogue_number_spellings(sql_client):
    url = os.environ["CLASSICFY_TEST_DATABASE_URL"]
    works = [("k1", "Piano Sonata No. 11 in A, K.331: 1. Andante"),
             ("k2", "Piano Sonata No. 10 in C, K. 330: 1. Allegro"),
             ("k3", "Rondo, K.33"),
             ("o1", "Piano Sonata No. 14, Op. 27 No. 2"),
             ("o2", "Piano Sonata No. 1, Op.2 No. 1"),
             ("o3", "Les Adieux, Op.81a"),
             ("b1", "Prelude and Fugue in C, BWV846"),
             ("s1", "Liszt: S173/R14: Ballade"),
             ("x1", "Hob.XVI:48 and No.5"),
             ("x2", "Nook332 Dorian")]
    with psycopg.connect(url) as connection:
        cursor = connection.cursor()
        cursor.execute('INSERT INTO public.composer VALUES (%s, %s)', ("co7", "Test Composer"))
        cursor.executemany('INSERT INTO public.composition VALUES (%s, %s, %s, %s)',
                           [(work, title, "baroque", "co7") for work, title in works])
        cursor.executemany('''INSERT INTO public.performance ("performanceID", "sourcePerformanceID",
            "compositionID", "artistID", "eraGroup") VALUES (%s, %s, %s, %s, %s)''',
            [(f"p{work}", f"s{work}", work, "a1", "baroque") for work, _ in works])

    def ids(q):
        body = sql_client.get("/api/v1/compositions", params={"q": q, "limit": 100}).json()
        assert body["total"] == len(body["items"])
        return {item["compositionID"] for item in body["items"]}

    for q in ("K.331", "K. 331", "K 331", "K331", "k 331"):
        assert ids(q) == {"k1"}, q
    for q in ("K.330", "K330"):
        assert ids(q) == {"k2"}, q
    for q in ("Op.27", "Op. 27", "Op 27", "Op27"):
        assert ids(q) == {"o1"}, q
    for q in ("BWV 846", "BWV846", "BWV. 846"):
        assert ids(q) == {"b1"}, q
    assert ids("S 173") == {"s1"} and ids("Op 81a") == {"o3"} and ids("Op 81") == {"o3"}
    # A number at the end does not run on into more digits through the new rule...
    assert ids("K 33") == {"k3"} and ids("Op 2") == {"o2"}
    # ...while the unchanged substring match still finds what it found before.
    assert ids("K.33") == {"k1", "k3"} and ids("Op.2") == {"o2"}
    # Symbols inside a word, unsupported symbols and other text are not rewritten.
    assert ids("K 332") == set() and ids("K332") == {"x2"}
    assert ids("Hob XVI") == set() and ids("No 5") == set() and ids("No.5") == {"x1"}
    assert ids("in A, K 331: 1") == {"k1"}


def test_sql_search_ties_use_database_collation(sql_client):
    url = os.environ["CLASSICFY_TEST_DATABASE_URL"]
    with psycopg.connect(url) as connection:
        collation = connection.execute(
            "SELECT datcollate FROM pg_database WHERE datname = current_database()").fetchone()[0]
        cursor = connection.cursor()
        cursor.execute('INSERT INTO public.composer VALUES (%s, %s)', ("co6", "Frédéric Chopin"))
        works = [("e1", "Etude No. 1"), ("e2", "Étude No. 2"), ("e3", "Etude No. 3"), ("e4", "Zephyr")]
        cursor.executemany('INSERT INTO public.composition VALUES (%s, %s, %s, %s)',
                           [(work, title, "romantic_impressionist", "co6") for work, title in works])
        cursor.executemany('''INSERT INTO public.performance ("performanceID", "sourcePerformanceID",
            "compositionID", "artistID", "eraGroup") VALUES (%s, %s, %s, %s, %s)''',
            [(f"p{work}", f"s{work}", work, "a1", "romantic_impressionist") for work, _ in works])
    if collation in ("C", "POSIX"):
        pytest.skip("tie order needs a linguistic default collation")
    # All four are tier 5 (word start in "Frédéric Chopin"); "Étude" sorts beside "Etude", not after "Z".
    response = sql_client.get("/api/v1/compositions", params={"q": "Frédéric"}).json()
    assert [item["compositionID"] for item in response["items"]] == ["e1", "e2", "e3", "e4"]
    assert response["total"] == 4


def test_sql_detail_and_scoping(sql_client):
    assert sql_client.get("/api/v1/compositions/c1").json()["performanceCount"] == 3
    assert sql_client.get("/api/v1/compositions/c4").json()["performanceCount"] == 0
    assert sql_client.get("/api/v1/compositions/nope").status_code == 404
    rows = sql_client.get("/api/v1/compositions/c1/performances").json()
    assert rows["total"] == 3
    assert [item["performanceID"] for item in rows["items"]] == ["r0", "r1", "r2"]
    assert sql_client.get("/api/v1/compositions/c4/performances").json()["items"] == []
    assert sql_client.get("/api/v1/compositions/nope/performances").status_code == 404


def test_sql_performance_detail(sql_client):
    result = sql_client.get("/api/v1/performances/r1").json()
    assert result["sourcePerformanceID"] == "s1"
    assert result["composerName"] == "Chopin" and result["artistName"] == "Ashkenazy"
    assert result["clipStartSeconds"] == 1.2
    assert isinstance(result["clipStartSeconds"], float)
    assert result["relativeBinary"] == [-1, 1, 0, 1, -1]
    assert result["relativeValue"] == pytest.approx([-3.2, 2.1, 0.0, 1.4, -0.05])
    assert "performanceEmbedding" not in result
    empty = sql_client.get("/api/v1/performances/r3").json()
    assert empty["clipStartSeconds"] is None and empty["relativeValue"] is None
    assert sql_client.get("/api/v1/performances/nope").status_code == 404


def test_sql_connection_is_read_only(sql_client):
    with pytest.raises(DatabaseQueryError):
        with read_connection(Settings()) as connection:
            assert connection.execute("SHOW transaction_isolation").fetchone()["transaction_isolation"] == "repeatable read"
            assert connection.execute("SHOW statement_timeout").fetchone()["statement_timeout"] == "5s"
            connection.execute('INSERT INTO public.composer VALUES (%s, %s)', ("forbidden", "No"))
    assert connection.closed
    with psycopg.connect(os.environ["CLASSICFY_TEST_DATABASE_URL"]) as connection:
        assert connection.execute(
            'SELECT 1 FROM public.composer WHERE "composerID" = %s', ("forbidden",)
        ).fetchone() is None
