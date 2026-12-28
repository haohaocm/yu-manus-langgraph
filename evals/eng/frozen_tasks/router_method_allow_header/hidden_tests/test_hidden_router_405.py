from router import Router

def test_405_and_options():
    r = Router()
    r.add('GET', '/items', lambda: 'list')
    r.add('POST', '/items', lambda: 'created')
    assert r.dispatch('GET', '/items') == (200, {}, 'list')
    code, headers, body = r.dispatch('DELETE', '/items')
    assert code == 405 and headers['Allow'] == 'GET, OPTIONS, POST'
    code2, headers2, body2 = r.dispatch('OPTIONS', '/items')
    assert code2 == 204 and headers2['Allow'] == 'GET, OPTIONS, POST' and body2 == ''
    assert r.dispatch('GET', '/nope')[0] == 404
