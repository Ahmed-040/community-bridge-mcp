import pytest
from helpers import App

from community_bridge import db


@pytest.fixture
def app(tmp_path) -> App:
    path = tmp_path / "test.db"
    db.reset(path)
    return App(path)
