# Copyright: 2011 MoinMoin:ThomasWaldmann
# Copyright: 2024 MoinMoin:UlrichB
# License: GNU GPL v2 (or any later version), see LICENSE.txt for details.

"""
MoinMoin - protecting middleware.

This checks ACLs (access control lists), so a user will not be able to do
operations without the respective permissions.

Note: for method / attribute docs, please see the same methods / attributes in
      IndexingMiddleware class.
"""

from __future__ import annotations

from calendar import timegm
from datetime import datetime
from typing import Any, Generator, TYPE_CHECKING

import time

from whoosh.util.cache import lfu_cache

from moin import log
from moin.constants.keys import ACL, ALL_REVS, LATEST_REVS, ITEMID, FQNAMES, MTIME, NAME, NAMESPACE, PTIME
from moin.constants.namespaces import NAMESPACE_ALL
from moin.constants.rights import CREATE, READ, PUBREAD, WRITE, ADMIN, DESTROY, ACL_RIGHTS_CONTENTS
from moin.security import AccessControlList
from moin.storage.middleware.exceptions import AccessDenied
from moin.storage.types import ItemData, MetaData
from moin.utils.names import CompositeName, gen_fqnames, parent_names, split_fqname

if TYPE_CHECKING:
    from moin.config import AclConfig
    from moin.storage.middleware.indexing import IndexingMiddleware, Item, Revision
    from moin.user import User
    from whoosh.searching import Hit

logging = log.getLogger(__name__)


# max sizes of some lfu caches:
PARSE_CACHE = 100  # ACL string -> ACL object parsing:  acl, default > acls
EVAL_CACHE = 300  # ACL evaluation for some username / capability:  acl, default_acl, user_name, right > t/f
LOOKUP_CACHE = 200  # ACL lookup for some itemname:  itemid,fqname > acl
ACL_CACHE = 600  # avoid ACL recalculation: user, namespace, ACL, parents, right > True/false


def pchecker(right: str, allowed: bool, item) -> bool:
    """Check blog entry publication date."""
    if allowed and right == PUBREAD:
        # PUBREAD permission is only granted after publication time (ptime)
        # if PTIME is not defined, we use MTIME (which is usually in the past)
        # if MTIME is not defined, we use now.
        # TODO: implement new feature like PSTARTTIME <= now <= PENDTIME ?
        now = time.time()
        if isinstance(item, dict):
            # may_read_rev passes a meta dict, not an Item. Use the same
            # fallback order on its stored times.
            ptime = item.get(PTIME) or item.get(MTIME) or now
            if isinstance(ptime, datetime):
                ptime = timegm(ptime.timetuple())
        else:
            ptime = item.ptime or item.mtime or now
        allowed = now >= ptime
    return allowed


class ProtectingMiddleware:

    def __init__(self, indexer: IndexingMiddleware, user: User, acl_mapping: list[tuple[str, AclConfig]]):
        """
        This object is created at the start of a transaction. It is accessed via flaskg.storage.

        :param indexer: indexing middleware instance
        :param user: a User instance (used for checking permissions)
        :param acl_mapping: list of (name_prefix, acls) tuples, longest prefix first, '' last
                            acls = dict with before, default, after, hierarchic entries
        """
        self.indexer = indexer
        self.user = user
        self.acl_mapping = acl_mapping
        self.valid_rights = ACL_RIGHTS_CONTENTS
        # The ProtectingMiddleware exists just 1 request long, but might have
        # to parse and evaluate huge amounts of ACLs. We avoid doing same stuff
        # again and again by using some fresh lfu caches for each PMW instance.
        lfu_cache_decorator = lfu_cache(PARSE_CACHE)
        self.parse_acl = lfu_cache_decorator(self._parse_acl)
        lfu_cache_decorator = lfu_cache(EVAL_CACHE)
        self.eval_acl = lfu_cache_decorator(self._eval_acl)
        lfu_cache_decorator = lfu_cache(LOOKUP_CACHE)
        self.get_acls = lfu_cache_decorator(self._get_acls)
        lfu_cache_decorator = lfu_cache(ACL_CACHE)
        self.allows = lfu_cache_decorator(self._allows)
        # placeholder to show we are passing meta data around without affecting lfu caches
        self.meta: MetaData | None = None
        # Current items for the publish check, by itemid. ALL_REVS hits
        # carry no PTIME, so it is read from here, once per item.
        self._current_items: dict = {}
        # Filtered match lists, by query, index and extra args, so the count
        # and the page of one view share a single filter pass.
        self._filtered_lists: dict = {}

    def _clear_acl_cache(self):
        # if we have modified the backend somehow so ACL lookup is influenced,
        # this functions need to get called, so it clears the ACL cache.
        # ACL lookups afterwards will fetch fresh info from the lower layers.
        self.get_acls.cache_clear()
        self._current_items.clear()
        self._filtered_lists.clear()

    def _get_configured_acls(self, fqname: CompositeName):
        """
        for a fully-qualified itemname (namespace:name), get the acl configuration
        for that (part of the) namespace.

        :param fqname: fully qualified itemname
        :returns: acl configuration (acl dict from the acl_mapping)
        """
        for namespace, acls in self.acl_mapping:
            if namespace == fqname.namespace:
                return acls
        else:
            if fqname.namespace == NAMESPACE_ALL:
                # prevent traceback, /+index/all page has several links to /+index/all
                return {"default": "All:", "hierarchic": False, "after": "", "before": ""}
            raise ValueError(f"No acl_mapping entry found for item {fqname!r}")

    def _get_acls(self, itemid: str | None = None, fqname: CompositeName | None = None, idx_name: str | None = None):
        """
        return a list of (alternatively valid) effective acls for the item
        identified via itemid or fqname.
        this can be a list just containing the item's own acl (as only alternative),
        or a list with None, indicating no acl was found (in non-hierarchic mode).
        if hierarchic acl mode is enabled, a list of all valid parent acls will
        be returned.
        All lists are without considering before/default/after acls.
        """
        if itemid is not None:
            q = {ITEMID: itemid}
        elif fqname is not None:
            # itemid might be None for new, not yet stored items,
            # but we have fqname then
            q = fqname.query
        else:
            raise ValueError("need itemid or fqname")

        if self.meta:
            """use meta data if available to avoid index query"""
            meta_keys = [*self.meta.keys()]
            if (
                itemid
                and fqname
                and FQNAMES in meta_keys
                and ITEMID in meta_keys
                and itemid == self.meta[ITEMID]
                and fqname == self.meta[FQNAMES][0]
            ):
                if ACL in meta_keys:
                    acl = self.meta[ACL]
                    return [acl]
                if idx_name == LATEST_REVS and not self._get_configured_acls(fqname)["hierarchic"]:
                    # LATEST_REVS indexes the item ACL, so a hit without one
                    # has none. No storage lookup is needed.
                    return [None]

        # self.meta gave no ACL (ALL_REVS does not index ACLs), so read it
        # from storage.
        item: ProtectedItem | None = self.get_item(short=True, **q)
        acl = item.acl
        fqname = item.fqname
        if acl is not None:
            return [acl]

        if self._get_configured_acls(fqname)["hierarchic"]:
            # check parent(s), recursively
            parentids = item.parentids
            if parentids:
                acl_list = []
                for parentid in parentids:
                    pacls = self.get_acls(parentid, None)
                    acl_list.extend(pacls)
                return acl_list
        return [None]

    def _parse_acl(self, acl, default=""):
        return AccessControlList([acl], default=default, valid=self.valid_rights)

    def _eval_acl(self, acl, default_acl, user_name, right):
        aclobj = self.parse_acl(acl, default_acl)
        return aclobj.may(user_name, right)

    def query_parser(self, default_fields: list[str], idx_name: str = LATEST_REVS):
        return self.indexer.query_parser(default_fields, idx_name=idx_name)

    def search(self, q, idx_name: str = LATEST_REVS, **kw) -> Generator[ProtectedRevision]:
        for rev in self.indexer.search(q, idx_name, **kw):
            rev = ProtectedRevision(self, rev)
            if rev.allows(READ) or rev.allows(PUBREAD):
                yield rev

    def search_page(self, q, idx_name: str = LATEST_REVS, pagenum=1, pagelen=10, **kw) -> Generator[ProtectedRevision]:
        for rev in self.indexer.search_page(q, idx_name, pagenum, pagelen, **kw):
            rev = ProtectedRevision(self, rev)
            if rev.allows(READ) or rev.allows(PUBREAD):
                yield rev

    def search_meta(self, q, idx_name: str = LATEST_REVS, regex=None, **kw):
        """
        Yield an item's metadata, skipping any items where read permission is denied.

        The intended use of this method is to return the current rev metadata for all
        of the items in namespace subject to query restrictions. This is useful for reports
        such as Global Index, Global Tags, Wanted Items, Orphaned Items, etc.
        """
        # All revisions of an item use the current ACL, so check each item once.
        # The dict is local to this pass; the cached list above means the
        # pass runs once per view.
        verdicts: dict = {}
        for meta in self.indexer.search_meta(q, idx_name, regex=regex, **kw):
            meta[FQNAMES] = gen_fqnames(meta)
            result = self.may_read_rev(meta, verdicts, idx_name)
            if result:
                yield meta

    def may_read_rev(self, meta: MetaData | Hit, verdicts: dict | None = None, idx_name: str | None = None) -> bool:
        """
        Return true if user may read item revision represented by whoosh index hit.
        Called by ajaxsearch template, others.
        """
        if isinstance(meta, dict):
            fmeta: MetaData = meta
        else:
            # ajaxsearch.html passes a raw whoosh Hit, not a fields dict.
            # Its stored fields are the meta the checks below need.
            fmeta = meta.fields()
        if FQNAMES not in fmeta:
            # Raw index hits and item metas carry no FQNAMES, so _get_acls
            # could not match them to the item. Derive them on a copy.
            fmeta = dict(fmeta)
            fmeta[FQNAMES] = gen_fqnames(fmeta)
        itemid = fmeta.get(ITEMID)
        if verdicts is not None and itemid in verdicts:
            return verdicts[itemid]
        self.meta = fmeta
        self.fqnames = gen_fqnames(fmeta)
        # Not allows(): its cache key leaves out the item, and ALL_REVS hits
        # have no ACL, so one item's result would apply to every item.
        may_read = self._allows(
            tuple(self.user.name),
            fmeta.get(ACL, None),
            tuple(parent_names(fmeta[NAME])),
            fmeta[NAMESPACE],
            READ,
            idx_name,
        )
        if not may_read:
            # search() and documents() also admit PUBREAD, so do the same here.
            may_read = self._allows(
                tuple(self.user.name),
                fmeta.get(ACL, None),
                tuple(parent_names(fmeta[NAME])),
                fmeta[NAMESPACE],
                PUBREAD,
                idx_name,
            )
        if verdicts is not None and itemid is not None:
            verdicts[itemid] = may_read
        return may_read

    def full_acls(self, idx_name: str | None = None):
        """
        iterator over all alternatively possible full acls for this item,
        including before/default/after acl.
        """
        fqname = self.fqnames[0]
        itemid = self.meta[ITEMID]
        acl_cfg = self._get_configured_acls(fqname)
        before_acl = acl_cfg["before"]
        after_acl = acl_cfg["after"]
        for item_acl in self.get_acls(itemid, fqname, idx_name):
            if item_acl is None:
                item_acl = acl_cfg["default"]
            yield " ".join([before_acl, item_acl, after_acl])

    def _allows(self, user_names, acls, parentnames, namespace, right, idx_name: str | None = None) -> bool:
        """
        Check if usernames may have <right> access on this item.

        :param right: the right to check
        :param user_names: user names to use for permissions check (default is to
                          use the user names doing the current request)
        :rtype: bool
        :returns: True if you have permission or False
        """
        acl_cfg = self._get_configured_acls(self.fqnames[0])
        for user_name in user_names:
            for full_acl in self.full_acls(idx_name):
                allowed = self.eval_acl(full_acl, acl_cfg["default"], user_name, right)
                if allowed and pchecker(right, allowed, self._pubread_source(idx_name, right)):
                    return True
        return False

    def _pubread_source(self, idx_name: str | None, right: str):
        """Item or meta holding the times for the publish check.

        ALL_REVS hits carry no PTIME (it is indexed on LATEST_REVS only),
        so judge them by the current item's times, matching search().
        The current item is fetched once per itemid, and only when a
        PUBREAD grant actually needs its times.
        """
        if right == PUBREAD and idx_name == ALL_REVS and self.meta:
            itemid = self.meta.get(ITEMID)
            if itemid is not None:
                if itemid not in self._current_items:
                    item = self.get_item(itemid=itemid)
                    self._current_items[itemid] = item.item if item else None
                if self._current_items[itemid] is not None:
                    return self._current_items[itemid]
        return self.meta

    def _filtered_search_meta(self, q, idx_name, **kw):
        """
        Return every match for q on idx_name that the user may read.

        search_meta_page and search_results_size both use this list, so the
        pages and the count always agree.
        """
        # Lift the whoosh default limit of 10 so the list holds every hit.
        # A limit passed by the caller still applies.
        kw.setdefault("limit", None)
        key = (repr(q), idx_name, tuple(sorted((name, repr(value)) for name, value in kw.items())))
        if key not in self._filtered_lists:
            self._filtered_lists[key] = list(self.search_meta(q, idx_name=idx_name, **kw))
        return self._filtered_lists[key]

    def search_meta_page(self, q, idx_name=LATEST_REVS, pagenum=None, pagelen=None, **kw):
        """
        Yield a revision's metadata, skipping any items where read permission is denied.

        The intended use of this method is to return the rev metadata for a pagefull of
        the items in the namespace subject to query restrictions. This is useful for reports
        such as My Changes, Item History, etc.

        ACLs are checked on the full match list before paging, so every page
        but the last is full. search_results_size counts the same list.
        """
        pagenum = pagenum or 1
        pagelen = pagelen or 10
        filtered = self._filtered_search_meta(q, idx_name, **kw)
        # Clamp out-of-range pages: past-the-end shows the last page (not an
        # empty one), zero and negative show the first (not a tail slice).
        pages = (len(filtered) + pagelen - 1) // pagelen or 1
        pagenum = max(1, min(pagenum, pages))
        start = (pagenum - 1) * pagelen
        yield from filtered[start : start + pagelen]

    def search_results_size(self, q, idx_name=ALL_REVS, **kw):
        # Count only readable revisions. An unfiltered count tells the user
        # how many revisions are hidden from them.
        return len(self._filtered_search_meta(q, idx_name, **kw))

    def documents(self, idx_name=LATEST_REVS, **kw):
        for rev in self.indexer.documents(idx_name, **kw):
            rev = ProtectedRevision(self, rev)
            if rev.allows(READ) or rev.allows(PUBREAD):
                yield rev

    def document(self, idx_name=LATEST_REVS, **kw):
        rev = self.indexer.document(idx_name, **kw)
        if rev:
            rev = ProtectedRevision(self, rev)
            if rev.allows(READ) or rev.allows(PUBREAD):
                return rev

    def has_item(self, name):
        return self.indexer.has_item(name)

    def existing_items(self, names):
        # existence is not ACL-gated (same as has_item), so delegate directly
        return self.indexer.existing_items(names)

    def __getitem__(self, name):
        item = self.indexer[name]
        return ProtectedItem(self, item)

    def get_item(self, short=False, **query):
        item = self.indexer.get_item(short=short, **query)
        return ProtectedItem(self, item)

    def create_item(self, **query):
        item = self.indexer.create_item(**query)
        return ProtectedItem(self, item)

    def existing_item(self, **query):
        item = self.indexer.existing_item(**query)
        return ProtectedItem(self, item)

    def may(self, fqname, capability, usernames=None, item=None):
        if usernames is not None and isinstance(usernames, (bytes, str)):
            # we got a single username (maybe bytes), make a list of str:
            if isinstance(usernames, bytes):
                usernames = usernames.decode("utf-8")
            usernames = [usernames]
        # TODO Make sure that fqname must be a CompositeName class instance, not unicode or list.
        fqname = fqname[0] if isinstance(fqname, list) else fqname
        if isinstance(fqname, str):
            fqname = split_fqname(fqname)
        if item:
            item = ProtectedItem(self, item)
        else:
            item = self.get_item(short=True, **fqname.query)
        allowed = item.allows(capability, user_names=usernames)
        return allowed


class ProtectedItem:

    def __init__(self, protector: ProtectingMiddleware, item: Item) -> None:
        """
        :param protector: protector middleware
        :param item: item to protect
        """
        self.protector = protector
        self.item = item

    @property
    def itemid(self):
        return self.item.itemid

    @property
    def parentids(self):
        return self.item.parentids

    @property
    def parentnames(self):
        return self.item.parentnames

    @property
    def name(self):
        return self.item.name

    @property
    def fqname(self):
        return self.item.fqname

    @property
    def fqnames(self):
        return self.item.fqnames

    @property
    def acl(self):
        return self.item.acl

    def __bool__(self):
        return bool(self.item)

    def full_acls(self):
        """
        iterator over all alternatively possible full acls for this item,
        including before/default/after acl.
        """
        fqname = self.item.fqname
        if hasattr(self.item, "itemid"):
            itemid = self.item.itemid
        else:
            itemid = None
        acl_cfg = self.protector._get_configured_acls(fqname)
        before_acl = acl_cfg["before"]
        after_acl = acl_cfg["after"]
        for item_acl in self.protector.get_acls(itemid, fqname):
            if item_acl is None:
                item_acl = acl_cfg["default"]
            yield " ".join([before_acl, item_acl, after_acl])

    def allows(self, right, user_names=None):
        """Check if usernames may have <right> access on this item.

        :param right: the right to check
        :param user_names: user names to use for permissions check (default is to
                          use the user names doing the current request)
        :rtype: bool
        :returns: True if you have permission or False
        """
        if user_names is None:
            user_names = self.protector.user.name
        # must be a non-empty list of user names
        assert isinstance(user_names, list)
        assert user_names
        acl_cfg = self.protector._get_configured_acls(self.item.fqname)
        for user_name in user_names:
            for full_acl in self.full_acls():
                allowed = self.protector.eval_acl(full_acl, acl_cfg["default"], user_name, right)
                if allowed is True and pchecker(right, allowed, self.item):
                    return True
        return False

    def require(self, *capabilities):
        """require that at least one of the capabilities is allowed"""
        if not any(self.allows(c) for c in capabilities):
            capability = " or ".join(capabilities)
            raise AccessDenied(
                "item does not allow user '{!r}' to '{!r}' [{!r}]".format(
                    self.protector.user.name, capability, self.item.acl
                )
            )

    def iter_revs(self):
        self.require(READ)
        if self:
            for rev in self.item.iter_revs():
                yield ProtectedRevision(self.protector, rev, p_item=self)

    def __getitem__(self, revid):
        self.require(READ, PUBREAD)
        rev = self.item[revid]
        return ProtectedRevision(self.protector, rev, p_item=self)

    def get_revision(self, revid: str):
        return self[revid]

    def store_revision(
        self,
        meta: MetaData,
        data: ItemData,
        overwrite: bool = False,
        return_rev: bool = False,
        return_meta: bool = False,
        fqname: CompositeName | None = None,
        **kw: Any,
    ) -> tuple[CompositeName, MetaData] | ProtectedRevision | None:
        self.require(WRITE)
        if not self:
            self.require(CREATE)
        if overwrite:
            self.require(DESTROY)
        if meta.get(ACL) != self.acl:
            self.require(ADMIN)
        rev = self.item.store_revision(meta, data, overwrite=overwrite, return_rev=return_rev, fqname=fqname, **kw)
        if return_meta:
            # handle odd case where user changes or reverts ACLs and loses read permission
            # email notifications will be sent and user will get 403 on item show
            pr = ProtectedRevision(self.protector, rev, p_item=self)
            self.protector._clear_acl_cache()
            return (pr.fqname, pr.meta)
        self.protector._clear_acl_cache()
        return ProtectedRevision(self.protector, rev, p_item=self) if return_rev else None

    def store_all_revisions(self, meta, data):
        self.require(DESTROY)
        self.item.store_all_revisions(meta, data)
        self.protector._clear_acl_cache()

    def destroy_revision(self, revid):
        self.require(DESTROY)
        self.item.destroy_revision(revid)
        self.protector._clear_acl_cache()

    def destroy_all_revisions(self):
        for rev in self.item.iter_revs():
            self.destroy_revision(rev.revid)


class ProtectedRevision:

    def __init__(self, protector: ProtectingMiddleware, rev: Revision, p_item: ProtectedItem | None = None) -> None:
        """
        :param protector: Protector middleware
        :param rev: Revision to protect
        :param p_item: instance of ProtectedItem for rev.item (optional)
        """
        self.protector = protector
        self.rev = rev
        self.item = p_item or ProtectedItem(protector, rev.item)

    def allows(self, capability) -> bool:
        # to check allowance for a revision, we always ask the item
        return self.item.allows(capability)

    def require(self, *capabilities):
        """require that at least one of the capabilities is allowed"""
        if not any(self.allows(c) for c in capabilities):
            capability = " or ".join(capabilities)
            raise AccessDenied(
                "revision does not allow user '{!r}' to '{!r}' [{!r}]".format(
                    self.protector.user.name, capability, self.item.item.acl
                )
            )

    @property
    def revid(self) -> str:
        return self.rev.revid

    @property
    def name(self) -> str | None:
        return self.rev.name

    @property
    def fqname(self):
        return self.rev.fqname

    @property
    def fqnames(self):
        return self.rev.fqnames

    @property
    def meta(self):
        self.require(READ, PUBREAD)
        return self.rev.meta

    @property
    def data(self):
        self.require(READ, PUBREAD)
        return self.rev.data

    def close(self):
        self.rev.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, exc_tb):
        self.close()
