"""Test-only stdio entry point restricted to a private maple_test schema."""

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import sqlalchemy as sa
from pydantic import SecretStr

from app.config import postgres_url
from app.mcp_server import create_server, readonly_engine

url = postgres_url(SecretStr(os.environ["MCP_TEST_DATABASE_URL"]), "maple_test")
schema = os.environ["MCP_TEST_SCHEMA"]
if not re.fullmatch(r"py_test_[a-f0-9]{32}", schema):
    raise ValueError("Private test schema required")
engine = readonly_engine(url)


@sa.event.listens_for(engine, "connect")
def set_path(dbapi, record):
    with dbapi.cursor() as cursor:
        cursor.execute('SET search_path TO "' + schema + '"')
    dbapi.commit()


create_server(engine_factory=lambda: engine).run(transport="stdio")
