"""B+tree tests: random inserts compared with a dict, on small pages so nodes split often."""

import random

import pytest

from basaltdb.btree import BTree
from basaltdb.errors import StorageError
from basaltdb.pager import Pager


def open_pager(path):
    return Pager(str(path), page_size=512, sync=False)


@pytest.mark.parametrize("seed", range(30))
def test_random_inserts_match_a_dict(tmp_path, seed):
    rng = random.Random(seed)
    path = tmp_path / "tree.db"
    pager = open_pager(path)
    tree = BTree.create(pager)
    root = tree.root
    pager.commit()
    model = {}
    keys = rng.sample(range(-10_000, 10_000), rng.randint(1, 1500))
    for key in keys:
        value = rng.randbytes(rng.randint(0, tree.max_payload))
        tree.insert(key, value)
        model[key] = value
        if rng.random() < 0.01:  # commit, close and reopen part way through
            pager.commit()
            pager.close()
            pager = open_pager(path)
            tree = BTree(pager, root)
    pager.commit()

    assert list(tree.scan()) == sorted(model.items())
    assert tree.max_key() == max(model)
    for key in rng.sample(keys, min(50, len(keys))):
        assert tree.get(key) == model[key]
    assert tree.get(10_000) is None
    pager.close()


def test_root_page_stays_fixed_as_the_tree_grows(tmp_path):
    pager = open_pager(tmp_path / "tree.db")
    tree = BTree.create(pager)
    root = tree.root
    for key in range(20_000):
        tree.insert(key, b"x" * 8)
    assert tree.root == root
    assert tree.depth() >= 3
    assert [k for k, _ in tree.scan()] == list(range(20_000))
    pager.close()


def test_duplicate_keys_and_oversized_values_are_rejected(tmp_path):
    pager = open_pager(tmp_path / "tree.db")
    tree = BTree.create(pager)
    tree.insert(1, b"a")
    with pytest.raises(StorageError, match="duplicate"):
        tree.insert(1, b"b")
    with pytest.raises(StorageError, match="too large"):
        tree.insert(2, b"x" * (tree.max_payload + 1))
    assert list(tree.scan()) == [(1, b"a")]
    pager.close()


def test_rollback_discards_uncommitted_changes(tmp_path):
    pager = open_pager(tmp_path / "tree.db")
    tree = BTree.create(pager)
    for key in range(100):
        tree.insert(key, b"x" * 50)
    pager.commit()
    committed_pages = pager.page_count
    for key in range(100, 400):
        tree.insert(key, b"y" * 50)
    assert pager.page_count > committed_pages
    pager.rollback()
    assert pager.page_count == committed_pages
    assert [k for k, _ in tree.scan()] == list(range(100))
    pager.close()
