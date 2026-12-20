from textutils import slugify


def test_basic():
    assert slugify("Hello, World!") == "hello-world"


def test_numbers_and_dots():
    assert slugify("  Python 3.12  Release ") == "python-3-12-release"


def test_empty():
    assert slugify("") == ""
