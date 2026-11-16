# Copyright: 2011 MoinMoin:ThomasWaldmann
# License: GNU GPL v2 (or any later version), see LICENSE.txt for details.

"""
MoinMoin - indexing middleware tests.

Be careful with 'mtime' property values in item metadata:
moin relies on the existence of a strict ordering of item revisions. Quickly creating revisions for the same
item might result in revisions having the same mtime value and there is no way to tell which one is the latest.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from io import BytesIO
import hashlib
import time
import warnings
import pytest

from whoosh.query import Every, Term
from whoosh.searching import Searcher

from moin import flaskg
from moin.auth import GivenAuth
from moin.constants.itemtypes import ITEMTYPE_DEFAULT
from moin.constants.keys import (
    ACL,
    ACTION,
    ACTION_SAVE,
    ADDRESS,
    NAME,
    NAME_EXACT,
    SIZE,
    ITEMID,
    REVID,
    DATAID,
    HASH_ALGORITHM,
    CONTENT,
    COMMENT,
    LATEST_META,
    LATEST_REVS,
    ALL_REVS,
    NAMESPACE,
    NAMERE,
    NAMEPREFIX,
    CONTENTTYPE,
    ITEMTYPE,
    ITEMLINKS,
    REV_NUMBER,
    PARENTID,
    MTIME,
    SUBSCRIPTIONS,
)
from moin.constants.namespaces import NAMESPACE_USERS
from moin.storage.middleware.indexing import IndexingMiddleware, Item, Revision
from moin.storage.middleware.protecting import ProtectedItem, ProtectedRevision, ProtectingMiddleware
from moin.utils.names import split_fqname

from moin._tests import wikiconfig, update_item


def dumper(indexer, idx_name):
    print("*** %s ***" % idx_name)
    for kvs in indexer.dump(idx_name=idx_name):
        for k, v in kvs:
            print(k, repr(v)[:70])
        print()


class TestIndexingMiddlewareBase:

    reinit_storage = True  # Clean up after each test method

    if TYPE_CHECKING:

        def __init__(self) -> None:
            self.imw: IndexingMiddleware

    @pytest.fixture
    def _imw(self) -> None:
        self.imw = flaskg.unprotected_storage

    def get_item(self, name: str) -> Item:
        return self.imw[name]

    def store_revision(
        self,
        item: Item,
        data: bytes,
        *,
        mtime: int | None = None,
        acl: str | None = None,
        parent: Revision | None = None,
    ) -> Revision:
        meta = {ACTION: ACTION_SAVE, ADDRESS: "127.0.0.1", NAME: item.names.copy(), ITEMTYPE: ITEMTYPE_DEFAULT}
        if acl:
            meta[ACL] = acl
        if mtime:
            meta[MTIME] = mtime
        if parent:
            meta[PARENTID] = parent.revid
        revision = item.store_revision(meta, BytesIO(data), trusted=True, return_rev=True)
        assert revision
        return revision

    def store_three_revisions(self, acl: str | None = None):
        item_name = "foo"
        item = self.get_item(item_name)
        rev1 = self.store_revision(item, b"bar", mtime=1, acl=acl)
        rev2 = self.store_revision(item, b"baz", mtime=2, acl=acl, parent=rev1)
        rev3 = self.store_revision(item, b"...", mtime=3, acl=acl, parent=rev2)
        print("revids:", rev1.revid, rev2.revid, rev3.revid)
        return item, item_name, rev1.revid, rev2.revid, rev3.revid


@pytest.mark.usefixtures("_req_ctx", "_imw")
class TestIndexingMiddleware(TestIndexingMiddlewareBase):

    def test_nonexisting_item(self):
        item = self.get_item("foo")
        assert not item  # does not exist

    def test_store_revision(self):
        item_name = "foo"
        data = b"bar"
        item = self.get_item(item_name)
        assert item is not None
        assert not item  # item does not exist
        meta = {NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT}
        rev = item.store_revision(meta, BytesIO(data), return_rev=True)
        assert rev
        revid = rev.revid
        # Check if we have the revision now:
        item = self.imw[item_name]
        assert item  # does exist
        rev = item.get_revision(revid)
        assert rev.name == item_name
        assert rev.data.read() == data
        # check item now has an id
        assert item.itemid
        # ensure the items has just one revision:
        revids = [_rev.revid for _rev in item.iter_revs()]
        assert revids == [revid]

    def test_overwrite_revision(self):
        item_name = "foo"
        data = b"bar"
        newdata = b"baz"
        item = self.get_item(item_name)
        meta = {NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT, COMMENT: "spam"}
        rev = item.store_revision(meta, BytesIO(data), return_rev=True)
        assert rev
        revid = rev.revid
        # clear revision:
        meta = {NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT, COMMENT: "no spam", REVID: revid}
        item.store_revision(meta, BytesIO(newdata), overwrite=True)
        # check if the revision was overwritten:
        item = self.get_item(item_name)
        rev = item.get_revision(revid)
        assert rev
        assert rev.name == item_name
        assert rev.meta[COMMENT] == "no spam"
        assert rev.data.read() == newdata
        revids = [_rev.revid for _rev in item.iter_revs()]
        assert len(revids) == 1  # we still have the revision, cleared
        assert revid in revids  # it is still same revid

    def test_overwrite_revision_waits_out_concurrent_writer(self, monkeypatch):
        """
        Regression test: overwrite=True forces the synchronous (non-async)
        writer path in index_revision(), and that path used to call
        ix.writer() with no timeout -- so a writer already holding the
        index's write lock (e.g. a concurrent login/edit on the same
        site updating a user profile) made this raise an immediate,
        unhandled whoosh.index.LockError instead of just waiting
        briefly, as seen in production via an ERROR email triggered by a
        real login.
        """
        import threading

        from moin.storage.middleware import indexing as indexing_module

        monkeypatch.setattr(indexing_module, "SYNC_WRITER_BUDGET", 2.0, raising=False)
        monkeypatch.setattr(indexing_module, "INDEXER_TIMEOUT", 2.0)

        item_name = "foo"
        data = b"bar"
        newdata = b"baz"
        item = self.get_item(item_name)
        meta = {NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT, COMMENT: "spam"}
        rev = item.store_revision(meta, BytesIO(data), return_rev=True)
        revid = rev.revid

        # hold the write lock ourselves, simulating a concurrent writer
        lock = self.imw.ix[ALL_REVS].lock("WRITELOCK")
        assert lock.acquire()

        def release_soon():
            time.sleep(0.3)
            lock.release()

        releaser = threading.Thread(target=release_soon)
        releaser.start()
        try:
            start = time.monotonic()
            meta = {NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT, COMMENT: "no spam", REVID: revid}
            item.store_revision(meta, BytesIO(newdata), overwrite=True)
            elapsed = time.monotonic() - start
        finally:
            releaser.join()

        # must have actually waited for the lock, not failed instantly
        assert elapsed >= 0.25
        item = self.get_item(item_name)
        rev = item.get_revision(revid)
        assert rev.meta[COMMENT] == "no spam"
        assert rev.data.read() == newdata

    def test_sync_writer_budget_shared_across_indexes(self, monkeypatch):
        """
        The deadline budget is shared by the three sync writers of one
        store: staggered lock releases (at 1.0s, 1.8s and 2.6s, from
        sequential sleeps in the releaser thread) stretching past the
        budget still fail the store inside roughly one budget, where
        per-index budgets would have waited for every release.
        """
        import threading

        from whoosh.index import LockError

        from moin.storage.middleware import indexing as indexing_module

        monkeypatch.setattr(indexing_module, "SYNC_WRITER_BUDGET", 1.5, raising=False)
        monkeypatch.setattr(indexing_module, "INDEXER_TIMEOUT", 1.5)

        item_name = "sharedbudgetfoo"
        item = self.get_item(item_name)
        meta = {NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT, COMMENT: "spam"}
        rev = item.store_revision(meta, BytesIO(b"bar"), overwrite=True, return_rev=True)

        locks = {idx: self.imw.ix[idx].lock("WRITELOCK") for idx in (ALL_REVS, LATEST_REVS, LATEST_META)}
        for lock in locks.values():
            assert lock.acquire()
        held = set(locks)

        def releaser():
            for idx, delay in ((ALL_REVS, 1.0), (LATEST_REVS, 0.8), (LATEST_META, 0.8)):
                time.sleep(delay)
                locks[idx].release()
                held.discard(idx)

        thread = threading.Thread(target=releaser)
        start = time.monotonic()
        thread.start()
        try:
            with pytest.raises(LockError):
                meta2 = {NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT, COMMENT: "no spam", REVID: rev.revid}
                item.store_revision(meta2, BytesIO(b"baz"), overwrite=True)
            elapsed = time.monotonic() - start
        finally:
            thread.join(timeout=5)
            for idx in held:
                locks[idx].release()
        assert 1.0 <= elapsed < 2.2

    def test_lock_error_rolls_back_new_revision_only(self, monkeypatch):
        """
        A brand-new revision whose indexing fails past the budget is
        removed from the backend again: discovery reads only the index,
        so leaving it would make a retry create a duplicate. A revision
        that already existed is not removed on failure (the backend
        store already replaced its content in place before indexing
        ran; rolling back must not delete the revision outright).
        """
        from whoosh.index import LockError

        from moin.storage.middleware import indexing as indexing_module

        monkeypatch.setattr(indexing_module, "SYNC_WRITER_BUDGET", 0.6, raising=False)
        monkeypatch.setattr(indexing_module, "INDEXER_TIMEOUT", 0.6)

        def backend_revids():
            return {revid for _backend_name, revid in self.imw.backend}

        item_name = "rollbackfoo"
        item = self.get_item(item_name)
        meta = {NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT, COMMENT: "spam"}

        # brand-new revision, lock held past the budget: nothing remains
        revids_before = backend_revids()
        meta_ref = dict(meta)
        lock = self.imw.ix[ALL_REVS].lock("WRITELOCK")
        assert lock.acquire()
        try:
            with pytest.raises(LockError):
                item.store_revision(meta_ref, BytesIO(b"bar"), overwrite=True)
        finally:
            lock.release()
        assert backend_revids() == revids_before

        # drain the queued async term deletes before the fixture tears
        # the index directory down under the writer threads
        failed_revid = meta_ref[REVID]
        drain_deadline = time.monotonic() + 4
        while True:
            pending = 0
            for idx_name in (ALL_REVS, LATEST_REVS, LATEST_META):
                with self.imw.ix[idx_name].searcher() as searcher:
                    pending += len(list(searcher.search(Term(REVID, failed_revid), limit=1)))
            if not pending:
                break
            assert time.monotonic() < drain_deadline, "async rollback cleanup did not drain"
            time.sleep(0.05)
        time.sleep(1.0)  # async rollback delete writers finish their commit cycle before teardown

        # the same store succeeds once the lock is free
        rev = item.store_revision(dict(meta), BytesIO(b"bar"), overwrite=True, return_rev=True)
        assert rev.revid in backend_revids()

        # existing revision, lock held past the budget: not removed.
        # The backend store already replaced the content in place, so
        # rolling back must not delete it.
        revid = rev.revid
        lock = self.imw.ix[ALL_REVS].lock("WRITELOCK")
        assert lock.acquire()
        try:
            with pytest.raises(LockError):
                meta2 = {NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT, COMMENT: "no spam", REVID: revid}
                item.store_revision(meta2, BytesIO(b"baz"), overwrite=True)
        finally:
            lock.release()
        assert revid in backend_revids()
        assert self.get_item(item_name).get_revision(revid).revid == revid
        assert list(item.iter_revs())  # the item still has its revision

    def test_destroy_revision(self):
        item, item_name, revid0, revid1, revid2 = self.store_three_revisions()
        query = Term(NAME_EXACT, item_name)
        metas = {m[REVID]: m for m in flaskg.storage.search_meta(query, idx_name=ALL_REVS)}
        rev1_mtime = metas[revid1][MTIME]
        # destroy a non-current revision:
        item.destroy_revision(revid0)
        # check if the revision was destroyed:
        metas = {m[REVID]: m for m in flaskg.storage.search_meta(query, idx_name=ALL_REVS)}
        revids = list(metas.keys())
        print("after destroy revid0", revids)
        assert sorted(revids) == sorted([revid1, revid2])
        # validate parent id of remaining revision is updated
        assert PARENTID not in metas[revid1]
        # validate mtime not updated
        assert rev1_mtime == metas[revid1][MTIME]
        # validate revid2 is still the current one
        metas = {m[REVID]: m for m in flaskg.storage.search_meta(query)}
        assert 1 == len(metas)
        assert revid2 in metas
        # destroy a current revision:
        item = self.get_item(item_name)
        item.destroy_revision(revid2)
        # check if the revision was destroyed:
        item = self.get_item(item_name)
        query = Term(NAME_EXACT, item_name)
        metas = flaskg.storage.search_meta(query, idx_name=ALL_REVS)
        revids = [meta[REVID] for meta in metas]
        print("after destroy revid2", revids)
        assert sorted(revids) == sorted([revid1])
        # destroy the last revision left:
        item.destroy_revision(revid1)
        # check if the revision was destroyed:
        item = self.get_item(item_name)
        query = Term(NAME_EXACT, item_name)
        metas = flaskg.storage.search_meta(query, idx_name=ALL_REVS)
        revids = [meta[REVID] for meta in metas]
        print("after destroy revid1", revids)
        assert sorted(revids) == sorted([])

    def test_destroy_middle_revision(self):
        item, item_name, revid0, revid1, revid2 = self.store_three_revisions()
        # destroy the middle revision:
        item.destroy_revision(revid1)
        with item.get_revision(revid2) as rev:
            # validate that the parentid of remaining rev was updated
            assert rev.meta[PARENTID] == revid0

    def test_destroy_item(self):
        revids = []
        item_name = "foo"
        item = self.get_item(item_name)
        rev = self.store_revision(item, b"bar", mtime=1)
        revids.append(rev.revid)
        rev = self.store_revision(item, b"baz", mtime=1)
        revids.append(rev.revid)
        # destroy item:
        item.destroy_all_revisions()
        # check if the item was destroyed:
        item = self.imw[item_name]
        assert not item  # does not exist

    def test_all_revisions(self):
        item_name = "foo"
        item = self.get_item(item_name)
        item.store_revision({NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT}, BytesIO(b"does not count, different name"))
        item_name = "bar"
        item = self.get_item(item_name)
        item.store_revision({NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT}, BytesIO(b"1st"))
        item.store_revision({NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT}, BytesIO(b"2nd"))
        item = self.get_item(item_name)
        revs = [rev.data.read() for rev in item.iter_revs()]
        assert len(revs) == 2
        assert set(revs) == {b"1st", b"2nd"}

    def test_latest_revision(self):
        item_name = "foo"
        item = self.get_item(item_name)
        item.store_revision({NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT}, BytesIO(b"does not count, different name"))
        item_name = "bar"
        item = self.get_item(item_name)
        item.store_revision({NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT}, BytesIO(b"1st"))
        expected_rev = item.store_revision(
            {NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT}, BytesIO(b"2nd"), return_rev=True
        )
        assert expected_rev
        revs = list(self.imw.documents(name=item_name))
        assert len(revs) == 1  # there is only 1 latest revision
        assert expected_rev.revid == revs[0].revid  # it is really the latest one

    def test_sort_by_mtime_uses_columns(self):
        # MTIME and REV_NUMBER are sortable (stored as columns), so sorting by them does
        # not need to walk the whole index. The sort order must be by MTIME, then REV_NUMBER.
        item_name = "foo"
        item = self.get_item(item_name)
        revids = {}
        for rev_number, mtime in [(1, 5), (2, 5), (3, 2)]:
            meta = {
                ACTION: ACTION_SAVE,
                ADDRESS: "127.0.0.1",
                NAME: [item_name],
                ITEMTYPE: ITEMTYPE_DEFAULT,
                MTIME: mtime,
                REV_NUMBER: rev_number,
            }
            rev = item.store_revision(meta, BytesIO(b"x"), trusted=True, return_rev=True)
            assert rev
            revids[rev_number] = rev.revid
        for idx_name in (ALL_REVS, LATEST_REVS, LATEST_META):
            with self.imw.ix[idx_name].searcher() as searcher:
                assert searcher.reader().has_column(MTIME), idx_name
                assert searcher.reader().has_column(REV_NUMBER), idx_name
        metas = self.imw.search_meta(
            Term(ITEMID, item.itemid), idx_name=ALL_REVS, sortedby=[MTIME, REV_NUMBER], reverse=True, limit=None
        )
        assert [meta[REVID] for meta in metas] == [revids[2], revids[1], revids[3]]

    def test_sort_by_name_uses_columns(self):
        # NAME_EXACT is sortable (stored as a column holding the first name), so sorting by it does not need
        # to walk the whole index. An item without a name (e.g. a deleted one) must be indexable as well.
        for names in (["b"], ["c", "a2"], ["a1"]):
            item = self.get_item(names[0])
            meta = {ACTION: ACTION_SAVE, ADDRESS: "127.0.0.1", NAME: names, ITEMTYPE: ITEMTYPE_DEFAULT}
            assert item.store_revision(meta, BytesIO(b"x"), trusted=True, return_rev=True)
        item = self.get_item("gone")
        for names in (["gone"], []):
            meta = {ACTION: ACTION_SAVE, ADDRESS: "127.0.0.1", NAME: names, NAMESPACE: "", ITEMTYPE: ITEMTYPE_DEFAULT}
            assert item.store_revision(meta, BytesIO(b"x"), trusted=True, return_rev=True)
        for idx_name in (ALL_REVS, LATEST_REVS, LATEST_META):
            with self.imw.ix[idx_name].searcher() as searcher:
                assert searcher.reader().has_column(NAME_EXACT), idx_name
            metas = self.imw.search_meta(Every(), idx_name=idx_name, sortedby=NAME_EXACT, limit=None)
            # sorted by first name, the nameless revision first; only ALL_REVS has the old revision of "gone"
            expected = [[], ["a1"], ["b"], ["c", "a2"]] + ([["gone"]] if idx_name == ALL_REVS else [])
            assert [meta[NAME] for meta in metas] == expected, idx_name

    def test_search_meta_invalid_regex_returns_empty(self):
        # A regex that does not compile ("[[[" leaves the character
        # set unterminated) must yield no hits instead of raising
        # re.error out of the search.
        item_name = "foo"
        item = self.get_item(item_name)
        item.store_revision({NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT}, BytesIO(b"1st"))
        query = Term(NAME_EXACT, item_name)
        assert list(flaskg.storage.search_meta(query, regex="[[[")) == []

    def test_search_meta_ambiguous_regex_returns_empty(self):
        # A regex that compiles but raises a FutureWarning for an ambiguous
        # nested character set must also yield no hits without leaking the
        # warning to the caller.
        item_name = "foo"
        item = self.get_item(item_name)
        item.store_revision({NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT}, BytesIO(b"1st"))
        query = Term(NAME_EXACT, item_name)
        with warnings.catch_warnings():
            warnings.simplefilter("error", FutureWarning)
            assert list(flaskg.storage.search_meta(query, regex="[[a]")) == []

    def test_search_meta_valid_regex_matches(self):
        # Control: a compiling regex still filters hits normally.
        item_name = "foo"
        item = self.get_item(item_name)
        item.store_revision({NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT}, BytesIO(b"1st"))
        query = Term(NAME_EXACT, item_name)
        metas = list(flaskg.storage.search_meta(query, regex="f.o"))
        assert len(metas) == 1
        assert metas[0][NAME] == [item_name]

    def test_auto_meta(self):
        item_name = "foo"
        data = b"bar"
        item = self.imw[item_name]
        rev = item.store_revision({NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT}, BytesIO(data), return_rev=True)
        assert rev
        print(repr(rev.meta))
        assert rev.name == item_name
        assert rev.meta[SIZE] == len(data)
        assert rev.meta[HASH_ALGORITHM] == hashlib.new(HASH_ALGORITHM, data).hexdigest()
        assert ITEMID in rev.meta
        assert REVID in rev.meta
        assert DATAID in rev.meta

    def test_meta_itemlinks_moin(self):
        meta1 = {CONTENTTYPE: "text/x.moin.wiki;charset=utf-8", ITEMTYPE: ITEMTYPE_DEFAULT, REV_NUMBER: 1}
        rev1 = update_item("item01", meta1, "[[Home]] [[users/user]] [[/Subitem01]]")
        assert "Home" in rev1.meta[ITEMLINKS]
        assert "users/user" in rev1.meta[ITEMLINKS]
        assert "item01/Subitem01" in rev1.meta[ITEMLINKS]
        meta2 = {
            CONTENTTYPE: "text/x.moin.wiki;charset=utf-8",
            NAME: ["user"],
            NAMESPACE: NAMESPACE_USERS,
            ITEMTYPE: ITEMTYPE_DEFAULT,
            REV_NUMBER: 1,
        }
        rev2 = update_item("%s/user" % NAMESPACE_USERS, meta2, "[[users/usr1]] [[../usr2]]")
        assert "users/usr1" in rev2.meta[ITEMLINKS]
        assert "users/usr2" in rev2.meta[ITEMLINKS]

    def test_documents(self):
        item_name = "foo"
        item = self.imw[item_name]
        item.store_revision({NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT}, BytesIO(b"x"), return_rev=True)
        rev2 = item.store_revision({NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT}, BytesIO(b"xx"), return_rev=True)
        assert rev2
        item.store_revision({NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT}, BytesIO(b"xxx"), return_rev=True)
        rev = self.imw.document(idx_name=ALL_REVS, size=2)
        assert rev
        assert rev.revid == rev2.revid
        revs = list(self.imw.documents(idx_name=ALL_REVS, size=2))
        assert len(revs) == 1
        assert revs[0].revid == rev2.revid

    def test_xml_document(self):
        """Test that XML documents can be stored and indexed."""
        item_name = "foo"
        item = self.imw[item_name]
        meta = {NAME: [item_name], CONTENTTYPE: "text/xml;charset=utf-8", ITEMTYPE: ITEMTYPE_DEFAULT}
        rev = item.store_revision(meta, BytesIO(b'<?xml version="1.0" encoding="UTF-8"?>'), return_rev=True)
        assert rev

    def test_index_rebuild(self):
        # first we index some stuff the slow "on-the-fly" way:
        expected_latest_revids = []
        item = self.get_item("foo")
        r = self.store_revision(item, b"does not count, different name", mtime=1)
        expected_latest_revids.append(r.revid)
        item = self.get_item("bar")
        self.store_revision(item, b"1st", mtime=2)
        r = self.store_revision(item, b"2nd", mtime=3)
        expected_latest_revids.append(r.revid)

        # now we remember the index contents built that way:
        expected_latest_revs = list(self.imw.documents())
        expected_all_revs = list(self.imw.documents(idx_name=ALL_REVS))

        print("*** all on-the-fly:")
        dumper(self.imw, ALL_REVS)
        print("*** latest on-the-fly:")
        dumper(self.imw, LATEST_REVS)

        # now kill the index and do a full rebuild
        self.imw.close()
        self.imw.destroy()
        self.imw.create()
        self.imw.rebuild()
        self.imw.open()

        # read the index contents built that way:
        all_revs = list(self.imw.documents(idx_name=ALL_REVS))
        latest_revs = list(self.imw.documents())
        latest_revids = [rev.revid for rev in latest_revs]

        print("*** all rebuilt:")
        dumper(self.imw, ALL_REVS)
        print("*** latest rebuilt:")
        dumper(self.imw, LATEST_REVS)

        # should be all the same, order does not matter:
        print(len(expected_all_revs), sorted(expected_all_revs))
        print(len(all_revs), sorted(all_revs))
        assert sorted(expected_all_revs) == sorted(all_revs)
        assert sorted(expected_latest_revs) == sorted(latest_revs)
        assert sorted(latest_revids) == sorted(expected_latest_revids)

    def test_index_update(self):
        # first we index some stuff the slow "on-the-fly" way:
        expected_all_revids = []
        expected_latest_revids = []
        missing_revids = []

        item = self.get_item("updated")
        r = self.store_revision(item, b"updated 1st", mtime=1)
        expected_all_revids.append(r.revid)
        # we update this item below, so we don't add it to expected_latest_revids

        item = self.get_item("destroyed")
        r = self.store_revision(item, b"destroyed 1st", mtime=2)
        destroy_revid = r.revid
        # we destroy this item below, so we don't add it to expected_all_revids and expected_latest_revids

        item = self.get_item("stayssame")
        r = self.store_revision(item, b"stayssame 1st", mtime=3)
        expected_all_revids.append(r.revid)
        # we update this item below, so we don't add it to expected_latest_revids
        r = self.store_revision(item, b"stayssame 2nd", mtime=4)
        expected_all_revids.append(r.revid)
        expected_latest_revids.append(r.revid)

        dumper(self.imw, ALL_REVS)
        dumper(self.imw, LATEST_REVS)

        # now build a fresh index at tmp location:
        self.imw.create(tmp=True)
        self.imw.rebuild(tmp=True)

        # while the fresh index still sits at the tmp location, we update and add some items.
        # this will not change the fresh index, but the old index we are still using.
        item = self.imw["updated"]
        r = self.store_revision(item, b"updated 2nd", mtime=5)
        expected_all_revids.append(r.revid)
        expected_latest_revids.append(r.revid)
        missing_revids.append(r.revid)

        item = self.get_item("added")
        r = self.store_revision(item, b"added 1st", mtime=6)
        expected_all_revids.append(r.revid)
        expected_latest_revids.append(r.revid)
        missing_revids.append(r.revid)

        item = self.get_item("destroyed")
        item.destroy_revision(destroy_revid)

        # now switch to the not-quite-fresh-any-more index we have built:
        self.imw.close()
        self.imw.move_index()
        self.imw.open()

        dumper(self.imw, ALL_REVS)
        dumper(self.imw, LATEST_REVS)

        # read the index contents we have now:
        all_revids = [doc[REVID] for doc in self.imw._documents(idx_name=ALL_REVS)]
        latest_revids = [doc[REVID] for doc in self.imw._documents()]

        # this index is outdated:
        for missing_revid in missing_revids:
            assert missing_revid not in all_revids
            assert missing_revid not in latest_revids

        # update the index:
        self.imw.close()
        self.imw.update()
        self.imw.open()

        dumper(self.imw, ALL_REVS)
        dumper(self.imw, LATEST_REVS)

        # read the index contents we have now:
        all_revids = [doc[REVID] for doc in self.imw._documents(idx_name=ALL_REVS)]
        latest_revids = [doc[REVID] for doc in self.imw._documents()]

        # now it should have the previously missing rev and all should be as expected:
        for missing_revid in missing_revids:
            assert missing_revid in all_revids
            assert missing_revid in latest_revids
        assert sorted(all_revids) == sorted(expected_all_revids)
        assert sorted(latest_revids) == sorted(expected_latest_revids)

    def test_revision_contextmanager(self):
        # check if rev.data is closed after leaving the with-block
        item_name = "foo"
        meta = {NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT}
        data = b"some test content"
        item = self.get_item(item_name)

        data_file = BytesIO(data)
        with item.store_revision(meta, data_file, return_rev=True) as rev:
            assert rev
            assert rev.data.read() == data
            revid = rev.revid
        with pytest.raises(ValueError):
            rev.data.read()
        with item.get_revision(revid) as rev:
            assert rev.data.read() == data
        with pytest.raises(ValueError):
            rev.data.read()

    def test_meta_does_not_open_data(self):
        item_name = "foo"
        data = b"some test content"
        item = self.get_item(item_name)
        revid = self.store_revision(item, data).revid
        rev = self.get_item(item_name).get_revision(revid)
        # a key not in the index makes Meta load the metadata from the backend:
        assert "no_such_key" not in rev.meta
        assert rev._data is None  # loading the metadata did not open the data
        rev = self.get_item(item_name).get_revision(revid)
        # iterating the metadata also loads it from the backend:
        assert dict(rev.meta)[ADDRESS] == "127.0.0.1"
        assert rev._data is None
        with rev:
            assert rev.data.read() == data

    def test_indexed_content(self):
        # TODO: this is a very simple check that assumes that data is put 1:1
        # into index' CONTENT field.
        item_name = "foo"
        meta = {NAME: [item_name], CONTENTTYPE: "text/plain;charset=utf-8", ITEMTYPE: ITEMTYPE_DEFAULT}
        data = b"some test content\n"
        item = self.get_item(item_name)
        data_file = BytesIO(data)
        with item.store_revision(meta, data_file, return_rev=True) as rev:
            expected_revid = rev.revid
        doc = self.imw._document(content="test")
        assert doc is not None
        assert expected_revid == doc[REVID]
        assert doc[CONTENT] == data.decode()

    def test_indexing_subscriptions(self):
        item_name = "foo"
        meta = {NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT, SUBSCRIPTIONS: [f"{NAME}::foo", f"{NAMERE}::.*"]}
        item = self.get_item(item_name)
        item.store_revision(meta, BytesIO(item_name.encode("utf-8")))
        doc1 = self.imw.document(subscription_ids=f"{NAME}::foo")
        doc2 = self.imw.document(subscription_patterns=f"{NAMERE}::.*")
        assert doc1 is not None
        assert doc2 is not None
        doc3 = self.imw.document(subscription_ids=f"{NAMERE}::.*")
        doc4 = self.imw.document(subscription_patterns=f"{NAMEPREFIX}::foo")
        assert doc3 is None
        assert doc4 is None

    def test_namespaces(self):
        item_name_n = "normal"
        item = self.get_item(item_name_n)
        rev_n = item.store_revision(
            {NAME: [item_name_n], CONTENTTYPE: "text/plain;charset=utf-8", ITEMTYPE: ITEMTYPE_DEFAULT},
            BytesIO(item_name_n.encode("utf-8")),
            return_rev=True,
        )
        item_name_u = "%s/user" % NAMESPACE_USERS
        fqname_u = split_fqname(item_name_u)
        item = self.imw.get_item(**fqname_u.query)
        rev_u = item.store_revision(
            {
                NAME: [fqname_u.value],
                NAMESPACE: fqname_u.namespace,
                CONTENTTYPE: "text/plain;charset=utf-8",
                ITEMTYPE: ITEMTYPE_DEFAULT,
            },
            BytesIO(item_name_u.encode("utf-8")),
            return_rev=True,
        )
        item = self.get_item(item_name_n)
        rev_n = item.get_revision(rev_n.revid)
        assert rev_n.meta[NAMESPACE] == ""
        assert rev_n.meta[NAME] == [item_name_n]
        item = self.get_item(item_name_u)
        rev_u = item.get_revision(rev_u.revid)
        assert rev_u.meta[NAMESPACE] == NAMESPACE_USERS
        assert rev_u.meta[NAME] == [item_name_u.split("/")[1]]

    def test_document_lookup(self, monkeypatch):
        # the same name in two namespaces
        for name in ("same", f"{NAMESPACE_USERS}/same"):
            fqname = split_fqname(name)
            self.imw.get_item(**fqname.query).store_revision(
                {
                    NAME: [fqname.value],
                    NAMESPACE: fqname.namespace,
                    CONTENTTYPE: "text/plain;charset=utf-8",
                    ITEMTYPE: ITEMTYPE_DEFAULT,
                },
                BytesIO(name.encode()),
            )

        def documents(self, **kw):
            raise AssertionError("a lookup must not collect all documents matching each term")

        # searcher.document() would use documents()
        monkeypatch.setattr(Searcher, "documents", documents)
        for short in (False, True):
            for namespace in ("", NAMESPACE_USERS):
                doc = self.imw._document(short=short, **{NAME_EXACT: "same", NAMESPACE: namespace})
                assert (doc[NAMESPACE], doc[NAME]) == (namespace, ["same"])
            assert self.imw._document(short=short, **{NAME_EXACT: "same", NAMESPACE: "nonexisting"}) is None
            assert self.imw._document(short=short, **{NAME_EXACT: "other", NAMESPACE: ""}) is None
        item = self.imw.get_item(**split_fqname(f"{NAMESPACE_USERS}/same").query)
        assert self.imw._document(**{ITEMID: item.itemid})[NAMESPACE] == NAMESPACE_USERS

    def test_invalidated_searchers_are_closed(self):
        # writes with reads in between must not accumulate open searchers in the context
        item = self.get_item("foo")
        for i in range(10):
            self.store_revision(item, b"data %d" % i)
            assert self.imw.has_item("foo")
        assert flaskg._whoosh_retired_searchers == {}
        assert len(flaskg._whoosh_searchers) <= len(self.imw.ix)  # at most one per index

    def test_searcher_in_use_is_closed_after_use(self, monkeypatch):
        closed = []
        close_searcher = IndexingMiddleware._close_searcher

        def recording_close_searcher(searcher):
            closed.append(searcher)
            close_searcher(searcher)

        monkeypatch.setattr(IndexingMiddleware, "_close_searcher", staticmethod(recording_close_searcher))
        for name in ("a", "b", "c"):
            self.store_revision(self.get_item(name), name.encode())
        docs = self.imw._documents()
        first = next(docs)
        searcher = flaskg._whoosh_searchers[LATEST_REVS]
        # a write while the generator still uses the searcher: it must stay open
        self.store_revision(self.get_item("d"), b"d")
        assert searcher not in closed
        assert list(flaskg._whoosh_retired_searchers.values()) == [searcher]
        rest = list(docs)  # would raise ReaderClosed if the searcher was closed
        assert {first[NAME][0]} | {doc[NAME][0] for doc in rest} == {"a", "b", "c"}
        # the last user is done: the retired searcher got closed
        assert flaskg._whoosh_retired_searchers == {}
        assert closed.count(searcher) == 1

    def test_parentnames(self):
        item = self.get_item("child")
        item.store_revision(
            {
                NAME: ["child", "p1/a", "p2/b", "p2/c", "p3/p4/d"],
                CONTENTTYPE: "text/plain;charset=utf-8",
                ITEMTYPE: ITEMTYPE_DEFAULT,
            },
            BytesIO(b""),
        )
        item = self.get_item("child")
        assert item.parentnames == {"p1", "p2", "p3/p4"}  # one p2 duplicate removed


@pytest.mark.usefixtures("_req_ctx", "_pmw")
class TestProtectedIndexingMiddleware:

    reinit_storage = True  # Clean up after each test method

    if TYPE_CHECKING:

        def __init__(self):
            self.pmw: ProtectingMiddleware

    @pytest.fixture
    def cfg(self):
        class Config(wikiconfig.Config):
            auth = [GivenAuth(user_name="joe", autocreate=True)]

        return Config

    @pytest.fixture
    def _pmw(self) -> None:
        self.pmw = flaskg.storage

    def get_item(self, name: str) -> ProtectedItem:
        return self.pmw[name]

    def test_documents(self):
        item_name = "public"
        item = self.get_item(item_name)
        r = item.store_revision(
            {NAME: [item_name], ACL: "joe:read", ITEMTYPE: ITEMTYPE_DEFAULT},
            BytesIO(b"public content"),
            return_rev=True,
        )
        assert r is not None
        assert isinstance(r, ProtectedRevision)
        revid_public = r.revid
        revids = [
            rev.revid for rev in self.pmw.documents() if rev.name != "joe"
        ]  # the user profile is a revision in the backend
        assert revids == [revid_public]

    def test_getitem(self):
        item_name = "public"
        item = self.get_item(item_name)
        r = item.store_revision(
            {NAME: [item_name], ACL: "joe:read", ITEMTYPE: ITEMTYPE_DEFAULT},
            BytesIO(b"public content"),
            return_rev=True,
        )
        assert r is not None
        assert isinstance(r, ProtectedRevision)
        revid_public = r.revid
        # now testing:
        item_name = "public"
        item = self.get_item(item_name)
        r = item[revid_public]
        assert r.data.read() == b"public content"

    def test_perf_create_only(self):
        pytest.skip("usually we do no performance tests")
        # determine create revisions performance
        # for the memory backend we use, this is likely mostly building the indexes
        item_name = "foo"
        item = self.get_item(item_name)
        for i in range(100):
            item.store_revision(
                {NAME: [item_name], MTIME: i, ACL: "joe:create joe:read", ITEMTYPE: ITEMTYPE_DEFAULT},
                BytesIO(b"some content"),
            )

    def test_perf_create_read(self):
        pytest.skip("usually we do no performance tests")
        # determine create + read revisions performance
        # for the memory backend we use, this is likely mostly building the indexes and
        # doing index lookups name -> itemid, itemid -> revids list
        item_name = "foo"
        item = self.get_item(item_name)
        for i in range(100):
            item.store_revision(
                {NAME: [item_name], MTIME: i, ACL: "joe:create joe:read", ITEMTYPE: ITEMTYPE_DEFAULT},
                BytesIO(b"rev number {}".format(i)),
            )
        for r in item.iter_revs():
            # print r.meta
            # print r.data.read()
            pass
