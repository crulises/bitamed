from app.security import hash_ip, hash_token


def test_same_ip_hashes_the_same():
    assert hash_ip("203.0.113.7") == hash_ip("203.0.113.7")


def test_different_ips_hash_differently():
    assert hash_ip("203.0.113.7") != hash_ip("203.0.113.8")


def test_missing_ip_is_none():
    assert hash_ip(None) is None
    assert hash_ip("") is None


def test_ip_hash_never_contains_the_address():
    assert "203.0.113.7" not in hash_ip("203.0.113.7")


def test_ip_hash_and_token_hash_do_not_collide_by_construction():
    # Different keys: an IP hash must not be usable as a token hash.
    assert hash_ip("x")[:32] != hash_token("x")[:32]
