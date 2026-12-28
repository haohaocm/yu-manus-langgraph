from router import PriorityRouter

def test_priority_independent_of_registration_order():
    r = PriorityRouter()
    r.add('/files/{rest:path}', 'wildcard')
    r.add('/files/{name}', 'param')
    r.add('/files/latest', 'static')
    assert r.resolve('/files/latest') == ('static', {})
    assert r.resolve('/files/readme.md') == ('param', {'name': 'readme.md'})
    assert r.resolve('/files/a/b/c.txt') == ('wildcard', {'rest': 'a/b/c.txt'})
    assert r.resolve('/other/x') is None
