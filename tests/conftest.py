import pytest

from groundsql.db import Database
from groundsql.sample import build


@pytest.fixture(scope="session")
def db_path(tmp_path_factory):
    return build(tmp_path_factory.mktemp("data") / "shop.db")


@pytest.fixture()
def db(db_path):
    d = Database(db_path)
    yield d
    d.close()
