import pytest
from csvkit import parse_csv_line

def test_rfc4180_line():
    assert parse_csv_line('a,"b,c","d""e",f') == ['a', 'b,c', 'd"e', 'f']
    with pytest.raises(ValueError):
        parse_csv_line('a,"unclosed')
