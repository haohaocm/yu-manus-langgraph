import pytest

import report
import service
import users


def test_get_user_exists():
    assert users.get_user(2) == {"id": 2, "name": "Bob"}


def test_old_name_removed():
    assert not hasattr(users, "get_usr")


def test_get_user_missing_raises():
    with pytest.raises(KeyError):
        users.get_user(99)


def test_greeting():
    assert service.greeting(1) == "Hello, Alice!"


def test_report():
    assert report.names_report([3, 1]) == ["Carol", "Alice"]
