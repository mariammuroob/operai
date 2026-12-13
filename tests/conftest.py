import pytest

from database import reset_and_seed


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "test.db"
    reset_and_seed(path)
    return path
