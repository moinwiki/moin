# Copyright: 2011 MoinMoin:ThomasWaldmann
# License: GNU GPL v2 (or any later version), see LICENSE.txt for details.

"""
MoinMoin - protecting middleware tests.
"""

from __future__ import annotations

import time

import pytest

from io import BytesIO
from typing import TYPE_CHECKING

from moin.config import AclConfig
from moin.constants.itemtypes import ITEMTYPE_DEFAULT
from moin.constants.keys import (
    ACL,
    ALL_REVS,
    CONTENTTYPE,
    LATEST_REVS,
    MTIME,
    NAME,
    NAME_EXACT,
    ITEMTYPE,
    PARENTID,
    PTIME,
    REVID,
)
from moin.storage.middleware.exceptions import AccessDenied
from moin.storage.middleware.protecting import ProtectedRevision, ProtectingMiddleware
from moin.user import User
from whoosh.query import Or, Term

from .test_indexing import TestIndexingMiddlewareBase

UNPROTECTED = "unprotected"
PROTECTED = "protected"

UNPROTECTED_CONTENT = b"unprotected content"
PROTECTED_CONTENT = b"protected content"

acl_mapping = [
    ("", AclConfig(before="", default="joe:read,write,create,admin All:read,write,create", after="", hierarchic=False)),
    (
        "users",
        AclConfig(before="", default="joe:read,write,create,admin All:read,write,create", after="", hierarchic=False),
    ),
]


class FakeUser(User):
    """
    Fake user object; provides user.name.
    """

    def __init__(self, name):
        self.name = [name]

    @property
    def name0(self):
        return self.name[0]


@pytest.mark.usefixtures("_req_ctx", "_imw", "_protected_imw")
class TestProtectingMiddleware(TestIndexingMiddlewareBase):

    if TYPE_CHECKING:

        def __init__(self):
            self.pmw: ProtectingMiddleware

    @pytest.fixture
    def _protected_imw(self) -> None:
        self.pmw = ProtectingMiddleware(self.imw, FakeUser("joe"), acl_mapping=acl_mapping)

    def make_items(self, unprotected_acl: str, protected_acl: str):
        items = [(UNPROTECTED, unprotected_acl, UNPROTECTED_CONTENT), (PROTECTED, protected_acl, PROTECTED_CONTENT)]
        revids = []
        for item_name, acl, content in items:
            item = self.pmw[item_name]
            r = item.store_revision(
                {NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT, ACL: acl, CONTENTTYPE: "text/plain;charset=utf-8"},
                BytesIO(content),
                return_rev=True,
            )
            assert r is not None
            assert isinstance(r, ProtectedRevision)
            revids.append(r.revid)
        return revids

    def test_may_read_rev_accepts_whoosh_hit(self):
        # ajaxsearch.html passes raw whoosh Hits, not fields dicts. A
        # pubread item (read denied) must not crash the publish check.
        item = self.pmw["hitread"]
        r = item.store_revision(
            {
                NAME: ["hitread"],
                ITEMTYPE: ITEMTYPE_DEFAULT,
                ACL: "boss:read joe:pubread",
                CONTENTTYPE: "text/plain;charset=utf-8",
            },
            BytesIO(b"hitread"),
            return_rev=True,
        )
        assert r is not None
        query = Term(NAME_EXACT, "hitread")
        with self.imw.ix[LATEST_REVS].searcher() as searcher:
            hit = searcher.search(query, limit=None)[0]
            assert not isinstance(hit, dict)
            assert self.pmw.may_read_rev(hit) is True

    def test_search_meta_page_hides_unpublished_on_all_revs(self):
        # PTIME is indexed on LATEST_REVS only, so an ALL_REVS hit of an
        # unpublished entry falls back to MTIME (past) and looks readable.
        # Judge it by the current item's PTIME instead, matching search().
        future = int(time.time()) + 3600
        item = self.pmw["blogpost"]
        r = item.store_revision(
            {
                NAME: ["blogpost"],
                ITEMTYPE: ITEMTYPE_DEFAULT,
                ACL: "All:pubread",
                PTIME: future,
                CONTENTTYPE: "text/plain;charset=utf-8",
            },
            BytesIO(b"blogpost"),
            return_rev=True,
        )
        assert r is not None
        anon = ProtectingMiddleware(self.imw, FakeUser(""), acl_mapping=acl_mapping)
        query = Term(NAME_EXACT, "blogpost")
        assert list(anon.search_meta_page(query, idx_name=ALL_REVS, pagenum=1, pagelen=10)) == []
        assert [rev.revid for rev in anon.search(query, idx_name=ALL_REVS)] == []

    def test_size_and_page_share_one_filter_pass(self, monkeypatch):
        # History views call search_results_size then search_meta_page.
        # Both must share one filtered list, not build it twice.
        item = self.pmw["multirev"]
        for _ in range(4):
            r = item.store_revision(
                {
                    NAME: ["multirev"],
                    ITEMTYPE: ITEMTYPE_DEFAULT,
                    ACL: "joe:read,write",
                    CONTENTTYPE: "text/plain;charset=utf-8",
                },
                BytesIO(b"multirev"),
                return_rev=True,
            )
            assert r is not None
        scans = []
        unpatched_search_meta = self.pmw.indexer.search_meta

        def counting_search_meta(q, idx_name=LATEST_REVS, regex=None, **kw):
            scans.append(1)
            return unpatched_search_meta(q, idx_name, regex=regex, **kw)

        monkeypatch.setattr(self.pmw.indexer, "search_meta", counting_search_meta)
        assert self.pmw.search_results_size(Term(NAME_EXACT, "multirev"), idx_name=ALL_REVS) == 4
        page = list(self.pmw.search_meta_page(Term(NAME_EXACT, "multirev"), idx_name=ALL_REVS, pagenum=1, pagelen=10))
        assert len(page) == 4
        assert len(scans) == 1

    def test_may_read_rev_knows_index_for_raw_hits(self, monkeypatch):
        # Raw index hits carry no FQNAMES, so the LATEST_REVS shortcut missed
        # and every ACL-less hit cost a storage lookup. Telling may_read_rev
        # the index restores the lookup-free path.
        for name in ["bare01", "bare02", "bare03"]:
            item = self.pmw[name]
            r = item.store_revision(
                {NAME: [name], ITEMTYPE: ITEMTYPE_DEFAULT, CONTENTTYPE: "text/plain;charset=utf-8"},
                BytesIO(b"bare"),
                return_rev=True,
            )
            assert r is not None
        query = Or([Term(NAME_EXACT, "bare01"), Term(NAME_EXACT, "bare02"), Term(NAME_EXACT, "bare03")])
        fetches = []
        unpatched_get_item = self.pmw.get_item

        def counting_get_item(*args, **kwargs):
            fetches.append(1)
            return unpatched_get_item(*args, **kwargs)

        monkeypatch.setattr(self.pmw, "get_item", counting_get_item)
        with self.imw.ix[LATEST_REVS].searcher() as searcher:
            hits = list(searcher.search(query, limit=None))
            assert len(hits) == 3
            assert [self.pmw.may_read_rev(hit) for hit in hits] == [True, True, True]
            assert len(fetches) == 3
            assert [self.pmw.may_read_rev(hit, None, LATEST_REVS) for hit in hits] == [True, True, True]
            assert len(fetches) == 3

    def test_search_meta_page_clamps_page_number(self):
        # Past-the-end pages rendered empty (whoosh paging used to show the
        # last page) and negative ones sliced from the end. Clamp to the
        # first and last page.
        for i in range(5):
            name = f"clamp{i:02d}"
            item = self.pmw[name]
            r = item.store_revision(
                {NAME: [name], ITEMTYPE: ITEMTYPE_DEFAULT, ACL: "joe:read", CONTENTTYPE: "text/plain;charset=utf-8"},
                BytesIO(b"clamp"),
                return_rev=True,
            )
            assert r is not None
        query = Or([Term(NAME_EXACT, f"clamp{i:02d}") for i in range(5)])
        first = [meta[REVID] for meta in self.pmw.search_meta_page(query, idx_name=ALL_REVS, pagenum=1, pagelen=2)]
        last = [meta[REVID] for meta in self.pmw.search_meta_page(query, idx_name=ALL_REVS, pagenum=3, pagelen=2)]
        assert len(first) == 2
        assert len(last) == 1
        past_end = [meta[REVID] for meta in self.pmw.search_meta_page(query, idx_name=ALL_REVS, pagenum=99, pagelen=2)]
        assert past_end == last
        before_start = [
            meta[REVID] for meta in self.pmw.search_meta_page(query, idx_name=ALL_REVS, pagenum=-2, pagelen=2)
        ]
        assert before_start == first

    def test_documents(self):
        revid_unprotected, revid_protected = self.make_items("joe:read", "boss:read")
        revids = [rev.revid for rev in self.pmw.documents()]
        assert revids == [revid_unprotected]  # without revid_protected!

    def test_search_acl_contract_unreadable_never_surfaced(self):
        # No search method may return an unreadable item, on either index.
        revid_unprotected, revid_protected = self.make_items("joe:read", "boss:read")
        query = Or([Term(NAME_EXACT, UNPROTECTED), Term(NAME_EXACT, PROTECTED)])
        for idx_name in (LATEST_REVS, ALL_REVS):
            assert [rev.revid for rev in self.pmw.search(query, idx_name=idx_name)] == [revid_unprotected]
            assert [rev.revid for rev in self.pmw.search_page(query, idx_name=idx_name)] == [revid_unprotected]
            assert [meta[REVID] for meta in self.pmw.search_meta(query, idx_name=idx_name)] == [revid_unprotected]
            assert [
                meta[REVID]
                for meta in self.pmw.search_meta_page(query, idx_name=idx_name, sortedby=[MTIME], pagenum=1, pagelen=10)
            ] == [revid_unprotected]
            assert [rev.revid for rev in self.pmw.documents(idx_name=idx_name)] == [revid_unprotected]
            assert self.pmw.search_results_size(query, idx_name=idx_name) == 1

    def test_search_results_size_counts_past_whoosh_default_limit(self):
        # whoosh returns 10 hits by default. The count must include all 12.
        names = [f"bulk{i:02d}" for i in range(12)]
        for name in names:
            item = self.pmw[name]
            r = item.store_revision(
                {NAME: [name], ITEMTYPE: ITEMTYPE_DEFAULT, ACL: "joe:read", CONTENTTYPE: "text/plain;charset=utf-8"},
                BytesIO(b"bulk"),
                return_rev=True,
            )
            assert r is not None
            assert isinstance(r, ProtectedRevision)
        query = Or([Term(NAME_EXACT, name) for name in names])
        assert self.pmw.search_results_size(query, idx_name=ALL_REVS) == len(names)
        # with no limit, the read filter keeps all 12 readable items
        assert len(list(self.pmw.search_meta(query, idx_name=ALL_REVS, limit=None))) == len(names)

    def test_search_meta_page_filters_before_paging(self):
        # 25 items, newest first: the 15 newest are unreadable, the 10 oldest
        # readable. Paging before filtering would leave page 1 empty.
        for i in range(25):
            name = f"page{i:02d}"
            acl = "boss:read" if i >= 10 else "joe:read"
            item = self.pmw[name]
            r = item.store_revision(
                {NAME: [name], ITEMTYPE: ITEMTYPE_DEFAULT, ACL: acl, MTIME: i, CONTENTTYPE: "text/plain;charset=utf-8"},
                BytesIO(b"paging"),
                return_rev=True,
            )
            assert r is not None
            assert isinstance(r, ProtectedRevision)
        query = Or([Term(NAME_EXACT, f"page{i:02d}") for i in range(25)])
        assert self.pmw.search_results_size(query, idx_name=ALL_REVS) == 10
        page1 = list(
            self.pmw.search_meta_page(query, idx_name=ALL_REVS, sortedby=[MTIME], reverse=True, pagenum=1, pagelen=10)
        )
        assert len(page1) == 10
        assert {meta[NAME][0] for meta in page1} == {f"page{i:02d}" for i in range(10)}
        # all readable revisions fit on page 1, so page 2 clamps to page 1
        page2 = list(
            self.pmw.search_meta_page(query, idx_name=ALL_REVS, sortedby=[MTIME], reverse=True, pagenum=2, pagelen=10)
        )
        assert page2 == page1

    def test_search_meta_memoizes_read_verdict_per_item(self, monkeypatch):
        # search_meta checks each item once, not once per revision. "memo" is
        # readable in all 4 revisions. "memo-hidden" locks joe out in its
        # second revision, so both its revisions stay hidden. A cache that
        # ignored the item would mix up the two.
        item = self.pmw["memo"]
        for _ in range(4):
            r = item.store_revision(
                {
                    NAME: ["memo"],
                    ITEMTYPE: ITEMTYPE_DEFAULT,
                    ACL: "joe:read,write",
                    CONTENTTYPE: "text/plain;charset=utf-8",
                },
                BytesIO(b"memo"),
                return_rev=True,
            )
            assert r is not None
            assert isinstance(r, ProtectedRevision)
        item = self.pmw["memo-hidden"]
        for acl in ["joe:read,write,admin", "boss:read,write"]:
            r = item.store_revision(
                {NAME: ["memo-hidden"], ITEMTYPE: ITEMTYPE_DEFAULT, ACL: acl, CONTENTTYPE: "text/plain;charset=utf-8"},
                BytesIO(b"memo"),
                return_rev=True,
            )
            assert r is not None
            assert isinstance(r, ProtectedRevision)
        query = Or([Term(NAME_EXACT, "memo"), Term(NAME_EXACT, "memo-hidden")])
        calls = []
        unpatched_allows = self.pmw._allows

        def counting_allows(*args, **kwargs):
            calls.append(1)
            return unpatched_allows(*args, **kwargs)

        monkeypatch.setattr(self.pmw, "_allows", counting_allows)
        metas = list(self.pmw.search_meta(query, idx_name=ALL_REVS))
        assert len(metas) == 4
        assert {meta[NAME][0] for meta in metas} == {"memo"}
        # 1 check for "memo" (READ), 2 for "memo-hidden" (READ, then
        # PUBREAD). Checking every revision would take 8.
        assert len(calls) == 3

    def test_latest_revs_aclless_items_skip_storage_lookup(self, monkeypatch):
        # LATEST_REVS indexes the item ACL, so listing items without an ACL
        # needs no storage lookup. ALL_REVS does not index ACLs, so history
        # reads the current ACL from storage.
        for name in ["free01", "free02", "free03"]:
            item = self.pmw[name]
            r = item.store_revision(
                {NAME: [name], ITEMTYPE: ITEMTYPE_DEFAULT, CONTENTTYPE: "text/plain;charset=utf-8"},
                BytesIO(b"free"),
                return_rev=True,
            )
            assert r is not None
            assert isinstance(r, ProtectedRevision)
        query = Or([Term(NAME_EXACT, "free01"), Term(NAME_EXACT, "free02"), Term(NAME_EXACT, "free03")])
        # a new current ACL hides every revision of "flip" on both indexes
        item = self.pmw["flip"]
        for acl in ["joe:read,write,admin", "boss:read,write"]:
            r = item.store_revision(
                {NAME: ["flip"], ITEMTYPE: ITEMTYPE_DEFAULT, ACL: acl, CONTENTTYPE: "text/plain;charset=utf-8"},
                BytesIO(b"flip"),
                return_rev=True,
            )
            assert r is not None
            assert isinstance(r, ProtectedRevision)
        fetches = []
        unpatched_get_item = self.pmw.get_item

        def counting_get_item(*args, **kwargs):
            fetches.append(1)
            return unpatched_get_item(*args, **kwargs)

        monkeypatch.setattr(self.pmw, "get_item", counting_get_item)
        metas = list(self.pmw.search_meta(query, idx_name=LATEST_REVS))
        assert len(metas) == 3
        assert fetches == []
        flip_query = Term(NAME_EXACT, "flip")
        assert list(self.pmw.search_meta(flip_query, idx_name=ALL_REVS)) == []
        assert list(self.pmw.search_meta(flip_query, idx_name=LATEST_REVS)) == []
        assert len(fetches) == 1

    def test_search_meta_admits_pubread(self):
        # An item with only pubread and no future ptime is readable through
        # every search method, on either index.
        item = self.pmw["pubread"]
        r = item.store_revision(
            {
                NAME: ["pubread"],
                ITEMTYPE: ITEMTYPE_DEFAULT,
                ACL: "joe:pubread",
                CONTENTTYPE: "text/plain;charset=utf-8",
            },
            BytesIO(b"pubread"),
            return_rev=True,
        )
        assert r is not None
        assert isinstance(r, ProtectedRevision)
        query = Term(NAME_EXACT, "pubread")
        for idx_name in (LATEST_REVS, ALL_REVS):
            assert [rev.revid for rev in self.pmw.search(query, idx_name=idx_name)] == [r.revid]
            assert [rev.revid for rev in self.pmw.search_page(query, idx_name=idx_name)] == [r.revid]
            assert [meta[REVID] for meta in self.pmw.search_meta(query, idx_name=idx_name)] == [r.revid]
            assert [
                meta[REVID] for meta in self.pmw.search_meta_page(query, idx_name=idx_name, pagenum=1, pagelen=10)
            ] == [r.revid]
            assert [rev.revid for rev in self.pmw.documents(idx_name=idx_name)] == [r.revid]
            assert self.pmw.search_results_size(query, idx_name=idx_name) == 1

    def test_getitem(self):
        revid_unprotected, revid_protected = self.make_items("joe:read", "boss:read")
        # Now testing:
        item = self.pmw[UNPROTECTED]
        r = item[revid_unprotected]
        assert r.data.read() == UNPROTECTED_CONTENT
        item = self.pmw[PROTECTED]
        with pytest.raises(AccessDenied):
            r = item[revid_protected]

    def test_write(self):
        revid_unprotected, revid_protected = self.make_items("joe:write", "boss:write")
        # Now testing:
        item = self.pmw[UNPROTECTED]
        item.store_revision(
            {
                NAME: [UNPROTECTED],
                ITEMTYPE: ITEMTYPE_DEFAULT,
                ACL: "joe:write",
                CONTENTTYPE: "text/plain;charset=utf-8",
            },
            BytesIO(UNPROTECTED_CONTENT),
        )
        item = self.pmw[PROTECTED]
        with pytest.raises(AccessDenied):
            item.store_revision(
                {
                    NAME: [PROTECTED],
                    ITEMTYPE: ITEMTYPE_DEFAULT,
                    ACL: "boss:write",
                    CONTENTTYPE: "text/plain;charset=utf-8",
                },
                BytesIO(UNPROTECTED_CONTENT),
            )

    def test_write_create(self):
        # Now testing:
        item_name = "newitem"
        item = self.pmw[item_name]
        item.store_revision(
            {NAME: [item_name], ITEMTYPE: ITEMTYPE_DEFAULT, CONTENTTYPE: "text/plain;charset=utf-8"},
            BytesIO(b"new content"),
        )

    def test_overwrite_revision(self):
        revid_unprotected, revid_protected = self.make_items("joe:write,destroy", "boss:write,destroy")
        # Now testing:
        item = self.pmw[UNPROTECTED]
        item.store_revision(
            {
                NAME: [UNPROTECTED],
                ITEMTYPE: ITEMTYPE_DEFAULT,
                ACL: "joe:write,destroy",
                CONTENTTYPE: "text/plain;charset=utf-8",
                REVID: revid_unprotected,
            },
            BytesIO(UNPROTECTED_CONTENT),
            overwrite=True,
        )
        item = self.pmw[PROTECTED]
        with pytest.raises(AccessDenied):
            item.store_revision(
                {
                    NAME: [PROTECTED],
                    ITEMTYPE: ITEMTYPE_DEFAULT,
                    ACL: "boss:write,destroy",
                    CONTENTTYPE: "text/plain;charset=utf-8",
                    REVID: revid_protected,
                },
                BytesIO(UNPROTECTED_CONTENT),
                overwrite=True,
            )

    def test_destroy_revision(self):
        revid_unprotected, revid_protected = self.make_items("joe:destroy", "boss:destroy")
        # Now testing:
        item = self.pmw[UNPROTECTED]
        item.destroy_revision(revid_unprotected)
        item = self.pmw[PROTECTED]
        with pytest.raises(AccessDenied):
            item.destroy_revision(revid_protected)

    def test_destroy_middle_revision(self):
        item, item_name, revid0, revid1, revid2 = self.store_three_revisions("joe:read,write,destroy")
        # Destroy the middle revision:
        item.destroy_revision(revid1)
        with item.get_revision(revid2) as rev:
            # Validate that the parentid of the remaining revision was updated
            assert rev.meta[PARENTID] == revid0

    def test_destroy_item(self):
        revid_unprotected, revid_protected = self.make_items("joe:destroy", "boss:destroy")
        # Now testing:
        item = self.pmw[UNPROTECTED]
        item.destroy_all_revisions()
        item = self.pmw[PROTECTED]
        with pytest.raises(AccessDenied):
            item.destroy_all_revisions()
