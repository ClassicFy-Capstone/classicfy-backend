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
from conftest import AUTH_HEADERS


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
