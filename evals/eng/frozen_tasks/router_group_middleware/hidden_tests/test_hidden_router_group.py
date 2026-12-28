from router import apply_middlewares, join_path

def test_join_path_and_onion_order():
    assert join_path('/api/', '/v1/users') == '/api/v1/users'
    assert join_path('/', '/') == '/'
    assert join_path('api', 'items/') == '/api/items'
    trace = []
    def m1(req, nxt):
        trace.append('m1_in')
        r = nxt(req)
        trace.append('m1_out')
        return r
    def m2(req, nxt):
        trace.append('m2_in')
        r = nxt(req)
        trace.append('m2_out')
        return r
    def h(req):
        trace.append('handler')
        return 'ok'
    assert apply_middlewares([m1, m2], h)({}) == 'ok'
    assert trace == ['m1_in', 'm2_in', 'handler', 'm2_out', 'm1_out']
