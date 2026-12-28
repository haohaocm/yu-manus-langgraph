from router import match_pattern

def test_typed_path_params():
    assert match_pattern('/users/{id:int}/posts/{slug}', '/users/42/posts/hello') == {'id': 42, 'slug': 'hello'}
    assert match_pattern('/users/{id:int}', '/users/abc') is None
    assert match_pattern('/users/{id:int}', '/users/-1') is None
    assert match_pattern('/a/b', '/a/b/c') is None
