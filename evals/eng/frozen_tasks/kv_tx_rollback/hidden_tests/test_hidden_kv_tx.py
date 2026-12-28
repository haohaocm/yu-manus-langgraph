import pytest
from kvstore import ConflictError, TransactionalKV

def test_tx_isolation_rollback_and_conflict():
    db = TransactionalKV()
    with db.begin() as tx0:
        tx0.set('a', 10)
        tx0.set('b', 20)
    with pytest.raises(RuntimeError):
        with db.begin() as tx_fail:
            tx_fail.set('a', 99)
            tx_fail.delete('b')
            assert tx_fail.get('b') is None
            raise RuntimeError('abort')
    assert db.get('a') == 10 and db.get('b') == 20
    t1 = db.begin()
    t2 = db.begin()
    assert t1.get('a') == 10
    assert t2.get('a') == 10
    t1.set('a', 11)
    t1.commit()
    t2.set('a', 12)
    t2.set('c', 30)
    with pytest.raises(ConflictError):
        t2.commit()
    assert db.get('a') == 11 and db.get('c') is None
