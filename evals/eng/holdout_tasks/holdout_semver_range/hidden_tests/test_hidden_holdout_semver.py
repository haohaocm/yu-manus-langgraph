from semverkit import satisfies

def test_semver_caret_and_tilde():
    assert satisfies('1.5.0', '^1.2.3') is True
    assert satisfies('2.0.0', '^1.2.3') is False
    assert satisfies('0.2.9', '^0.2.3') is True
    assert satisfies('0.3.0', '^0.2.3') is False
    assert satisfies('1.2.9', '~1.2.3') is True
    assert satisfies('1.3.0', '~1.2.3') is False
    assert satisfies('1.2.4-alpha.1', '^1.2.3') is False
