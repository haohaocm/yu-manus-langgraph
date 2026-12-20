import subprocess
import sys

import pytest


def test_import_in_fresh_process():
    proc = subprocess.run([sys.executable, "-c", "import shop"], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_public_api():
    import shop

    cart = shop.Cart().add("apple", 2).add("milk")
    assert cart.total() == 11
    assert shop.cart_total(cart) == 11
    assert shop.price_of("banana") == 2


def test_unknown_item():
    import shop

    with pytest.raises(KeyError):
        shop.Cart().add("caviar")
