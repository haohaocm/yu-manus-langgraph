from router import serve_with_etag

def test_etag_and_304():
    code, hdrs, data = serve_with_etag(b'hello world')
    assert code == 200 and data == b'hello world'
    etag = hdrs['ETag']
    assert etag.startswith('"') and etag.endswith('"') and len(etag) == 18
    assert serve_with_etag(b'hello world', if_none_match=etag) == (304, {'ETag': etag}, b'')
    assert serve_with_etag(b'hello world', if_none_match=f'"other", W/{etag}')[0] == 304
    assert serve_with_etag(b'hello world', if_none_match='*')[0] == 304
    assert serve_with_etag(b'hello world', if_none_match='"mismatch"')[0] == 200
