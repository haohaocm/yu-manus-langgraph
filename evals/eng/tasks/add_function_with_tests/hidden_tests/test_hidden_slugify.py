import pytest

from textutils import slugify, title_case


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Hello, World!", "hello-world"),
        ("  Python 3.12  Release ", "python-3-12-release"),
        ("a--b", "a-b"),
        ("", ""),
        ("!!!", ""),
        ("-Leading and trailing-", "leading-and-trailing"),
        ("MiXeD_Case_123", "mixed-case-123"),
    ],
)
def test_slugify(text, expected):
    assert slugify(text) == expected


def test_title_case_untouched():
    assert title_case("hello world") == "Hello World"
