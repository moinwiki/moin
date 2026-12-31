# Copyright: 2012 MoinMoin:CheerXiao
# Copyright: 2009 MoinMoin:ThomasWaldmann
# Copyright: 2009-2011 MoinMoin:ReimarBauer
# Copyright: 2009 MoinMoin:ChristopherDenter
# Copyright: 2008,2009 MoinMoin:BastianBlank
# Copyright: 2010 MoinMoin:ValentinJaniaut
# Copyright: 2010 MoinMoin:DiogenesAugusto
# Copyright: 2024 MoinMoin:UlrichB
# License: GNU GPL v2 (or any later version), see LICENSE.txt for details.

"""
MoinMoin - High-level (frontend) items

While moin.storage handles backend storage of items, this module focuses on higher-level, frontend operations such as showing and editing wiki items.

Each class in this module corresponds to an item type.
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, NamedTuple, Type, TYPE_CHECKING, TypeAlias, TypeVar
from typing_extensions import override

import difflib
import json
import re

from contextlib import ExitStack
from dataclasses import asdict, dataclass, field
from io import BytesIO, IOBase
from time import gmtime, time, strftime
from operator import attrgetter

from flask import request, Response, redirect, abort, url_for, flash

from flatland import Form
from flatland.validation import Validator

from markupsafe import Markup

from urllib.parse import unquote

from whoosh.query import Term, Prefix, And, Or, Not, NullQuery, Every

from moin import current_app, flaskg, log
from moin.constants.chartypes import CHARS_UPPER, CHARS_LOWER
from moin.constants.contenttypes import CONTENTTYPES_HELP_DOCS, CONTENTTYPE_NONEXISTENT, CONTENTTYPE_VARIABLES
from moin.constants.itemtypes import ITEMTYPE_NONEXISTENT, ITEMTYPE_USERPROFILE, ITEMTYPE_DEFAULT
from moin.constants.keys import (
    ACL,
    NAME,
    NAMES,
    NAMENGRAM,
    NAME_OLD,
    NAME_EXACT,
    MTIME,
    ITEMTYPE,
    CONTENTTYPE,
    SIZE,
    ACTION,
    ADDRESS,
    HOSTNAME,
    USERID,
    COMMENT,
    HASH_ALGORITHM,
    ITEMID,
    REVID,
    DATAID,
    CURRENT,
    PARENTID,
    NAMESPACE,
    UFIELDS_TYPELIST,
    UFIELDS,
    TRASH,
    REV_NUMBER,
    ACTION_SAVE,
    ACTION_REVERT,
    ACTION_TRASH,
    ACTION_RENAME,
    TAGS,
    TEMPLATE,
    LATEST_REVS,
    LATEST_META,
    EDIT_ROWS,
    FQNAMES,
    USERGROUP,
    WIKIDICT,
    LANGUAGE,
    SUMMARY,
)
from moin.constants.misc import LOCKED, LOCK
from moin.constants.namespaces import NAMESPACE_ALL, NAMESPACE_USERPROFILES
from moin.forms import RequiredText, OptionalText, Tags, Names, validate_name, NameNotValidError, OptionalMultilineText
from moin.i18n import _, L_
from moin.mail.sendmail import encodeSpamSafeEmail
from moin.signalling import item_modified
from moin.storage.middleware.exceptions import AccessDenied
from moin.themes import render_template
from moin.utils import diff3, rev_navigation, contain_identical_values, show_time, split_string
from moin.utils.diff_html import diff as html_diff
from moin.utils.edit_locking import Edit_Utils
from moin.utils.interwiki import url_for_item
from moin.utils.markup import safe_markup
from moin.utils.mime import get_charset
from moin.utils.names import CompositeName, split_fqname
from moin.utils.notifications import DESTROY_REV, DESTROY_ALL
from moin.utils.pysupport import load_package_modules
from moin.utils.registry import RegistryBase
from moin.utils.render import RenderContext

from .content import content_registry, Content, NonExistentContent, Draw, Text

if TYPE_CHECKING:
    from flask_babel import LazyString
    from flatland import Element
    from moin.storage.middleware.protecting import ProtectedItem, ProtectedRevision
    from moin.storage.types import MetaData
    from typing_extensions import Self
    from werkzeug.wrappers import Response as ResponseBase
    from whoosh.query import Query

logging = log.getLogger(__name__)

PreviewDiffItem: TypeAlias = tuple[int, Markup, int, Markup]

COLS = 80
ROWS_META = 10


@dataclass
class ItemDeletionResult:

    messages: list[str] = field(default_factory=list)
    itemnames: list[str] = field(default_factory=list)

    def __iadd__(self, other: ItemDeletionResult) -> ItemDeletionResult:
        assert other is not self
        self.itemnames += other.itemnames
        self.messages += other.messages
        return self

    def as_dict(self) -> dict[str, list[str]]:
        return asdict(self)


def find_matches(fq_name, s_re=None, e_re=None):
    """Find similar item names.

    :param fq_name: fqname to match
    :param s_re: start re for wiki matching
    :param e_re: end re for wiki matching
    :rtype: tuple
    :returns: start word, end word, matches dict
    """
    idx_name = LATEST_REVS
    qp = flaskg.storage.query_parser([NAMES, NAMENGRAM], idx_name=idx_name)
    q = qp.parse(fq_name.value)
    metas = flaskg.storage.search_meta(q, idx_name=idx_name, limit=None)
    fq_names = {fqname for meta in metas for fqname in meta[FQNAMES] if FQNAMES in meta}
    if fq_name in fq_names:
        fq_names.remove(fq_name)
    # Get matches using wiki way, start and end of word
    start, end, matches = wiki_matches(fq_name, fq_names, start_re=s_re, end_re=e_re)
    # Get the best 10 close matches
    close_matches = {}
    found = 0
    for fqname in close_match(fq_name, fq_names):
        if fqname not in matches:
            # Skip fqname already in matches
            close_matches[fqname] = 8
            found += 1
            # Stop after 10 matches
            if found == 10:
                break
    # Finally, merge both dicts
    matches.update(close_matches)
    return start, end, matches


def wiki_matches(fq_name, fq_names, start_re=None, end_re=None):
    """
    Get fqnames that starts or ends with same word as this fq_name.

    Matches are ranked like this:
        4 - item is subitem of fq_name
        3 - match both start and end
        2 - match end
        1 - match start

    :param fq_name: fqname to match
    :param fq_names: list of fqnames
    :param start_re: start word re (compile regex)
    :param end_re: end word re (compile regex)
    :rtype: tuple
    :returns: start, end, matches dict
    """
    if start_re is None:
        start_re = re.compile(f"([{CHARS_UPPER}][{CHARS_LOWER}]+)")
    if end_re is None:
        end_re = re.compile(f"([{CHARS_UPPER}][{CHARS_LOWER}]+)$")

    # If we don't get results with wiki words matching, fall back to
    # simple first word and last word, using spaces.
    item_name = fq_name.value
    words = item_name.split()
    match = start_re.match(item_name)
    if match:
        start = match.group(1)
    elif words:
        start = words[0]
    else:
        # item_name is empty or whitespace-only (e.g. a namespace root with
        # no item name, such as /+similar_names/help-common) -- nothing to
        # extract a first word from.
        start = item_name

    match = end_re.search(item_name)
    if match:
        end = match.group(1)
    elif words:
        end = words[-1]
    else:
        end = item_name

    matches = {}
    subitem = item_name + "/"

    # Find any matching item names and rank by type of match
    for fqname in fq_names:
        name = fqname.value
        if name.startswith(subitem):
            matches[fqname] = 4
        else:
            if name.startswith(start):
                matches[fqname] = 1
            if name.endswith(end):
                matches[fqname] = matches.get(name, 0) + 2

    return start, end, matches


def close_match(fq_name, fq_names):
    """Get close matches.

    Return all matching fqnames with rank above cutoff value.

    :param fq_name: fqname to match
    :param fq_names: list of fqnames
    :rtype: list
    :returns: list of matching item names, sorted by rank
    """
    if not fq_names:
        return []
    # Match using case insensitive matching
    # Make mapping from lower item names to fqnames.
    lower = {}
    for fqname in fq_names:
        name = fqname.value
        key = name.lower()
        if key in lower:
            lower[key].append(fqname)
        else:
            lower[key] = [fqname]
    # Get all close matches
    item_name = fq_name.value
    all_matches = difflib.get_close_matches(item_name.lower(), list(lower.keys()), n=len(lower), cutoff=0.6)

    # Replace lower names with original names
    matches = []
    for name in all_matches:
        matches.extend(lower[name])

    return matches


def _verify_parents(self, new_name, namespace, old_name=""):
    """
    If this is a subitem, verify all parent items exist. Return None if OK, raise error if not OK.
    """
    name_segments = new_name.split("/")
    for idx in range(len(name_segments) - 1):
        root_name = "/".join(name_segments[: idx + 1])
        fqname = CompositeName(namespace, NAME_EXACT, root_name)
        parent_item = flaskg.unprotected_storage.get_item(**fqname.query)
        if parent_item.itemid is None:
            raise MissingParentError(
                _("Cannot create or rename item '{new_name}' because parent '{parent_name}' is missing.").format(
                    new_name=new_name, parent_name=name_segments[idx]
                )
            )


def str_to_dict(data: str) -> dict[str, str]:
    """
    Convert wikidicts from multi-line input form:
        'First=first item\ntext with spaces=second item\nEmpty string=\nLast=last item\n',
    To dictionary:
        {'Last': 'last item', 'text with spaces': 'second item', 'Empty string': '', 'First': 'first item'}

    We want to make it easy for users to enter simple "key=val" pairs but store the data in
    metadata as a dict. Validation with error messages will occur later. Here we use hacks to
    force bad data into valid {key:value} pairs.

        Missing or too many "=" then do: {' ' + line: line}
        Duplicate key then do: {' ' + line: line}

    Rather than giving user validation mesages about leading/trailing blanks or empty lines later,
    we just remove them here and document the corrections with flash messages.
    """
    new_dict = {}
    lines = data.splitlines()
    for key_val in lines:
        if not key_val == key_val.strip():
            flash(
                L_("Removed leading or trailing blanks from WikiDict line: '{key_val}'.").format(key_val=key_val),
                "info",
            )
            key_val = key_val.strip()
        if not key_val:
            flash(_("Empty line in Wiki Dict discarded."), "info")
            continue  #
        kv = key_val.split("=")
        if not len(kv) == 2:
            new_dict[" " + key_val] = key_val
            continue
        k, v = kv
        if not k == k.strip():
            flash(
                L_("Removed leading or trailing blanks from WikiDict key: '{key_val}'.").format(key_val=key_val), "info"
            )
            k = k.strip()
        if not v == v.strip():
            flash(
                L_("Removed leading or trailing blanks from WikiDict value: '{key_val}'.").format(key_val=key_val),
                "info",
            )
            v = v.strip()
        if k in new_dict:
            new_dict[" " + key_val] = key_val
        else:
            new_dict[k] = v
    return new_dict


def dict_to_str(dic: dict[str, str]) -> str:
    """
    convert dict:
        {'First': 'first item', 'text with spaces': 'second item', 'Empty string': '', 'Last': 'last item'}
    to str:
        'First=first item\ntext with spaces=second item\nEmpty string=\nLast=last item\n'
    """
    lines = []
    for k, v in dic.items():
        lines.append(k + "=" + v)
    return "\r\n".join(lines)


class RegistryItem(RegistryBase["Item"]):

    class Entry(NamedTuple):
        factory: Callable[..., Item | None]
        itemtype: str
        display_name: str | LazyString
        description: str | LazyString
        order: int

        def __call__(self, itemtype: str, *args: Any, **kwargs: Any) -> Item | None:
            if self.itemtype == itemtype:
                return self.factory(*args, **kwargs)
            return None

        def __lt__(self, other: Any):
            if isinstance(other, self.__class__):
                return self.itemtype < other.itemtype
            return NotImplemented

    def __init__(self) -> None:
        super().__init__()
        self.shown_entries: list[RegistryItem.Entry] = []

    def register(self, entry: Entry, shown: bool) -> None:
        """
        Register a factory

        :param factory: Factory to register. Callable, must return an object.
        """
        if shown:
            self.shown_entries.append(entry)
            self.shown_entries.sort(key=attrgetter("order"))
        self._register(entry)


item_registry = RegistryItem()


ItemClass = TypeVar("ItemClass", bound="Item")


def register(cls: Type[ItemClass]) -> Type[ItemClass]:
    item_registry.register(
        RegistryItem.Entry(cls._factory, cls.itemtype, cls.display_name, cls.description, cls.order), cls.shown
    )
    return cls


class DummyRev(dict):
    """if we have no stored Revision, we use this dummy"""

    def __init__(self, item, itemtype=None, contenttype=None):
        self.item = item
        fqname = item.fqname
        self.meta = {ITEMTYPE: itemtype or ITEMTYPE_NONEXISTENT, CONTENTTYPE: contenttype or CONTENTTYPE_NONEXISTENT}
        self.data = BytesIO(b"")
        self.revid = None
        if item:
            self.meta[NAMESPACE] = fqname.namespace
            if fqname.field in UFIELDS_TYPELIST:
                if fqname.field == NAME_EXACT:
                    self.meta[NAME] = [fqname.value]
                else:
                    self.meta[fqname.field] = [fqname.value]
            else:
                self.meta[fqname.field] = fqname.value


class DummyItem:
    """if we have no stored Item, we use this dummy"""

    def __init__(self, fqname):
        self.fqname = fqname

    def list_revisions(self):
        return []  # same as an empty Item

    def destroy_all_revisions(self):
        return True


def get_storage_revision(
    fqname: CompositeName,
    itemtype: str | None = None,
    contenttype: str | None = None,
    rev_id: str = CURRENT,
    item: ProtectedItem | None = None,
) -> ProtectedRevision:
    """
    Get a storage Revision.

    If :item is supplied it is used as the storage Item; otherwise the storage
    Item is looked up with :name. If it is not found (either because the item
    doesn't exist or the user does not have the required permissions) a
    DummyItem is created, and a DummyRev is created with appropriate metadata
    properties and the "item" property pointing to the DummyItem. The DummyRev
    is then returned.

    If the previous step didn't end up with a DummyRev, the revision
    designated by :rev_id is then looked up. If it is not found, current
    revision is looked up and returned instead. If current revision is not
    found (i.e. the item has no revision), a DummyRev is created. (TODO: in
    the last two cases, emit warnings or throw exceptions.)

    :itemtype and :contenttype are used when creating a DummyRev, where
    metadata is not available from the storage.
    """
    rev_id = fqname.value if fqname.field == REVID else rev_id
    if 1:  # try:
        if item is None:
            item = flaskg.storage.get_item(**fqname.query)
        else:
            if item.fqname:
                fqname = item.fqname

    if not item:  # except NoSuchItemError:
        logging.debug(f"No such item: {fqname!r}")
        item = DummyItem(fqname)
        rev = DummyRev(item, itemtype, contenttype)
        logging.debug(f"Item {fqname!r}, created dummy revision with contenttype {contenttype!r}")
    else:
        logging.debug(f"Got item: {fqname!r}")
        try:
            rev = item.get_revision(rev_id)
        except KeyError:  # NoSuchRevisionError:
            try:
                rev = item.get_revision(CURRENT)  # fall back to current revision
                # XXX add some message about invalid revision
            except KeyError:  # NoSuchRevisionError:
                logging.debug(f"Item {fqname!r} has no revisions.")
                rev = DummyRev(item, itemtype, contenttype)
                logging.debug(f"Item {fqname!r}, created dummy revision with contenttype {contenttype!r}")
        logging.debug(f"Got item {fqname!r}, revision: {rev_id!r}")

    return rev


class BaseChangeForm(Form):
    # autofocus=True causes javascript autoscroll in textarea to fail when using Chrome, Opera, or Maxthon browsers
    comment = OptionalText.using(label=L_("Comment")).with_properties(
        placeholder=L_("Comment about your change"), autofocus=False
    )
    submit_label = L_("OK")
    preview_label = L_("Preview")
    cancel_label = L_("Cancel")


class CreateItemForm(BaseChangeForm):
    target = RequiredText.using(label=L_("Target")).with_properties(autofocus=True)


def acl_validate(acl_string: str | Element | None) -> bool:
    """
    Validate ACL strings, allowing special values 'None' and 'Empty'.

    In later processes, None means no item ACLs, so the configured default ACLs will be used.
    Empty is same as "". If there are no configured 'after' ACLs, then Empty and "" are equivalent to "All:".
    """
    all_rights = {"read", "write", "create", "destroy", "admin"}
    acls = str(acl_string)
    if acls in ("None", "Empty", ""):  # '' is not possible if field is required on form
        return True
    for acl in acls.split():
        acl_rules = acl.split(":")
        if len(acl_rules) == 2:
            who, rights = acl_rules
            if rights:
                for right in rights.split(","):
                    if right not in all_rights:
                        return False
        else:
            return False
    return True


class ACLValidator(Validator):
    """
    Meta Validator - currently used for validating ACLs only
    """

    acl_fail_msg = L_("The ACL string is invalid: {acl}")

    def validate(self, element: Element, state: Any) -> bool:
        if not acl_validate(element):
            message = self.acl_fail_msg.format(acl=element.value)
            flash(message, "error")
            return self.note_error(element, state, message)
        return True


class DictValidator(Validator):
    """
    validate wiki dicts
    """

    msg = L_("The Wiki Dict is invalid. The format is 'key=value', one per line, no commas.")

    @override
    def validate(self, element: Element, state: Any) -> bool:
        meta = state["meta"]
        if WIKIDICT in meta:
            for key, val in meta[WIKIDICT].items():
                if key[0] == " " and key[1:] == val:
                    # the data is malformed, val has original line in form
                    msg = L_("Invalid key=value pair: '{invalid}'. Nothing saved.").format(invalid=val)
                    flash(msg, "error")
                    return self.note_error(element, state, "msg")
        return True


class GroupValidator(Validator):
    """
    validate user groups
    """

    group_fail_msg = L_("The User Group list is invalid.")

    @override
    def validate(self, element: Element, state: Any) -> bool:
        no_dups = set()
        meta = state["meta"]
        if USERGROUP in meta:
            names = meta[USERGROUP]
            for name in names:
                if not name == name.strip():
                    msg = L_(
                        "Invalid user name, leading or trailing blanks not allowed: '{invalid}'. Nothing saved."
                    ).format(invalid=name)
                    flash(msg, "error")
                    return self.note_error(element, state, "group_fail_msg")
                if not name:
                    msg = L_("Invalid user name, null string not allowed: '{invalid}'. Nothing saved.").format(
                        invalid=name
                    )
                    flash(msg, "error")
                    return self.note_error(element, state, "group_fail_msg")
                if "," in name:
                    msg = L_("Invalid user name, ',' not allowed: '{invalid}'. Nothing saved.").format(invalid=name)
                    flash(msg, "error")
                    return self.note_error(element, state, "group_fail_msg")
                if name in no_dups:
                    msg = L_("Duplicate user name: '{invalid}'. Nothing saved.").format(invalid=name)
                    flash(msg, "error")
                    return self.note_error(element, state, "group_fail_msg")
                no_dups.add(name)
        return True


class BaseMetaForm(Form):
    # Flatland doesn't distinguish between empty value and nonexistent value,
    # use None for noneexistent and Empty for empty
    acl = (
        RequiredText.using(label=L_("ACL"))
        .with_properties(placeholder=L_("Access Control List - Use 'None' for default"))
        .validated_by(ACLValidator())
    )
    summary = OptionalText.using(label=L_("Summary")).with_properties(placeholder=L_("One-line summary of the item"))
    name = Names
    tags = Tags


class BaseModifyForm(BaseChangeForm):
    """
    This class is abstract and only defines two factory methods; see
    Item._ModifyForm for the implementation.
    """

    @classmethod
    def from_item(cls, item):
        """
        Construct an instance from :item.

        This class method is not supposed to be overridden; subclasses should
        override the _load method instead.
        """
        form = cls.from_defaults()
        form._load(item)
        return form

    @classmethod
    def from_request(cls, request):
        """
        Construct an instance from :request.

        Since the mapping from HTTP form (unlike from an Item instance) to
        Flatland Form is straightforward, there should be rarely any need to
        override this class method.
        """
        form = cls.from_flat(list(request.form.items()) + list(request.files.items()))
        return form


UNKNOWN_ITEM_GROUP = "Unknown Items"


def _build_contenttype_query(groups: list[str]) -> Query:
    """
    Build a Whoosh query from a list of contenttype groups.
    """
    queries = []
    for g in groups:
        # skip invalid group values (e.g. None) instead of raising KeyError
        if g not in content_registry.groups:
            continue
        for e in content_registry.groups[g]:
            ct_unicode = str(e.content_type)
            queries.append(Term(CONTENTTYPE, ct_unicode))
            queries.append(Prefix(CONTENTTYPE, ct_unicode + ";"))
    return Or(queries)


class IndexEntry(NamedTuple):
    relname: str
    fullname: CompositeName
    meta: MetaData


class MixedIndexEntry(NamedTuple):
    relname: str
    fullname: CompositeName
    meta: MetaData
    hassubitems: bool


def get_itemtype_specific_tags(itemtype: str) -> set[str]:
    """
    Returns the tags of a specific itemtype
    """
    with flaskg.storage.indexer.ix[LATEST_REVS].searcher() as searcher:
        items = searcher.search(Term(ITEMTYPE, itemtype), limit=None)
        tags = set()
        for item in items:
            tags.update(item[TAGS])
        return tags


class NameNotUniqueError(ValueError):
    """
    An item with the same name exists.
    """


class MissingParentError(ValueError):
    """
    Cannot create a subitem before creating the parent item.
    """


class FieldNotUniqueError(ValueError):
    """
    The Field is not a UFIELD(unique Field).
    Non unique fields can refer to more than one item.
    """


class UnsupportedItemType(ValueError):
    """
    Moin does not support the requested item type.
    """


class Item:
    """
    Highlevel (not storage) Item, wraps around a storage Revision
    """

    # placeholder values for registry entry properties
    itemtype = ""
    display_name = ""
    description = ""
    shown = True
    order = 0

    @classmethod
    def _factory(cls, *args: Any, **kwargs: Any) -> Self:
        return cls(*args, **kwargs)

    @staticmethod
    def create(
        name: str = "",
        *,
        itemtype: str | None = None,
        contenttype: str | None = None,
        rev_id: str = CURRENT,
        storage_item: ProtectedItem | None = None,
    ) -> Item:
        """
        Create a highlevel Item by looking up :name or directly wrapping
        :item and extract the Revision designated by :rev_id revision.

        The highlevel Item is created by creating an instance of Content
        subclass according to the item's contenttype metadata entry; The
        :contenttype argument can be used to override contenttype. It is used
        only when handling +convert (when deciding the contenttype of target
        item), +modify (when creating a new item whose contenttype is not yet
        decided), +diff and +diffraw (to coerce the Content to a common
        super-contenttype of both revisions).

        After that the Content instance, an instance of Item subclass is
        created according to the item's itemtype metadata entry, and the
        previously created Content instance is assigned to its content
        property.
        """
        fqname = split_fqname(name)
        if fqname.field not in UFIELDS:  # Need a unique key to extract stored item.
            raise FieldNotUniqueError(f"field {fqname.field} is not in UFIELDS")

        rev = get_storage_revision(fqname, itemtype, contenttype, rev_id, storage_item)
        contenttype = rev.meta.get(CONTENTTYPE) or contenttype
        logging.debug(f"Item {name!r}, got contenttype {contenttype!r} from revision meta")
        # logging.debug("Item %r, rev meta dict: %r" % (name, dict(rev.meta)))

        # XXX Cannot pass item=item to Content.__init__ via
        # content_registry.get yet, have to patch it later.
        content = Content.create(contenttype)

        itemtype = rev.meta.get(ITEMTYPE) or itemtype or ITEMTYPE_DEFAULT
        logging.debug(f"Item {name!r}, got itemtype {itemtype!r} from revision meta")
        if itemtype == "ticket":
            # wiki has old ticket item, for compatibility only
            itemtype = ITEMTYPE_DEFAULT

        try:
            item = item_registry.get(itemtype, fqname, rev=rev, content=content)
        except LookupError:
            raise UnsupportedItemType(f"{itemtype}")

        logging.debug(f"Item class {item.__class__!r} handles {itemtype!r}")
        content.item = item
        return item

    def __init__(self, fqname, rev: ProtectedRevision, content: Content | None = None):
        self.fqname = fqname
        self.rev = rev
        self.content = content

    def close(self) -> None:
        """
        Close the revision data (if it was opened).
        """
        close = getattr(self.rev, "close", None)
        if close is not None:
            close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type, exc_value, exc_tb) -> None:
        self.close()

    def get_meta(self):
        return self.rev.meta

    meta = property(fget=get_meta)

    @property
    def name(self) -> str:
        """
        returns the first name from the list of names.
        """
        try:
            return self.names[0]
        except IndexError:
            return ""

    @property
    def names(self) -> list[str]:
        """
        returns a list of 0..n names of the item
        If we are dealing with a specific name (e.g field being NAME_EXACT),
        move it to position 0 of the list, so the upper layer can use names[0]
        if they want that particular name and names for the whole list.
        TODO make the entire code to be able to use names instead of name
        """
        names = self.meta.get(NAME, [])
        if self.fqname.field == NAME_EXACT:
            try:
                names.remove(self.fqname.value)
            except ValueError:
                pass
            names.insert(0, self.fqname.value)
        return names

    # XXX Backward compatibility, remove soon
    @property
    def contenttype(self) -> str | None:
        return self.content.contenttype if self.content else None

    def _meta_info(self):
        return self.meta_to_dict(self.meta, use_filter=False)

    def meta_filter(self, meta):
        """kill metadata entries that we set automatically when saving"""
        kill_keys = [  # shall not get copied from old rev to new rev
            # As we have a special field for NAME we don't want NAME to appear in JSON meta.
            NAME,
            NAME_OLD,
            # are automatically implanted when saving
            REVID,
            DATAID,
            HASH_ALGORITHM,
            SIZE,
            COMMENT,
            MTIME,
            ACTION,
            ADDRESS,
            HOSTNAME,
            USERID,
        ]
        for key in kill_keys:
            meta.pop(key, None)
        return meta

    def meta_to_dict(self, meta, use_filter=True):
        """convert meta data from storage object to python dict"""
        meta = dict(meta)
        if use_filter:
            meta = self.meta_filter(meta)
        return meta

    def meta_text_to_dict(self, text):
        """convert meta data from a text fragment to a dict"""
        meta = json.loads(text)
        return self.meta_filter(meta)

    def meta_dict_to_text(self, meta, use_filter=True):
        """convert meta data from a dict to a text fragment"""
        meta = self.meta_to_dict(meta, use_filter)
        return json.dumps(meta, sort_keys=True, indent=2, ensure_ascii=False)

    def prepare_meta_for_modify(self, meta):
        """
        transform the meta dict of the current revision into a meta dict
        that can be used for saving next revision (after "modify").
        """
        meta = dict(meta)
        revid = meta.pop(REVID, None)
        if revid is not None:
            meta[PARENTID] = revid
        return meta

    def _rename(
        self, names: list[str], comment: str, action: str, delete: bool = False, do_subitems: bool = True
    ) -> ItemDeletionResult:
        """
        Process Delete and Rename actions.

        Delete removes all alias names, and at users option (do_subitems=True) all subitems of all aliases.
        Rename changes subitem names only when the parent name is removed/changed.
        """
        assert self.content
        result = ItemDeletionResult()
        self._save(self.meta, self.content.data, names=names, action=action, comment=comment, delete=delete)
        old_name = self.names if len(self.names) > 1 else self.names[0]
        new_name = names if len(names) > 1 else names[0]
        if delete:
            result.messages.append(L_('The item "{name}" was deleted.').format(name=old_name))
        else:
            # rename
            result.messages.append(
                L_('The item "{name}" was renamed to "{new_name}".').format(name=old_name, new_name=new_name)
            )
        removed_names = set(self.meta[NAME]) - set(names)
        removed_names = tuple(x + "/" for x in removed_names)
        if removed_names or delete:
            new_parent = names[0] + "/"  # new prefix that will adopt any orphaned subitems
            subitems = list(self.get_subitem_revs())
            for child in subitems:
                old_name = child.meta[NAME] if len(child.meta[NAME]) > 1 else child.meta[NAME][0]
                if delete and do_subitems:
                    child_newname = None
                    old_fqname = CompositeName(self.fqname.namespace, NAME_EXACT, child.meta[NAME][0])
                    with Item.create(old_fqname.fullname) as item:
                        item._save(
                            item.meta,
                            item.content.data,
                            names=child_newname,
                            action=action,
                            comment=comment,
                            delete=delete,
                        )
                        result.messages.append(L_('The subitem "{name}" was deleted.').format(name=old_name))
                    result.itemnames += [x.fullname for x in child.meta.revision.fqnames]
                else:  # rename
                    working_name = child.meta[NAME][:]
                    for child_oldname in child.meta[NAME]:
                        for removed_name in removed_names:
                            if child_oldname.startswith(removed_name):
                                old_prefixlen = len(removed_name)
                                child_newname = new_parent + child_oldname[old_prefixlen:]  # matched name
                                working_name = [child_newname if x == child_oldname else x for x in working_name]
                                old_fqname = CompositeName(self.fqname.namespace, NAME_EXACT, child_oldname)
                                with Item.create(old_fqname.fullname) as item:
                                    item._save(
                                        item.meta,
                                        item.content.data,
                                        names=working_name,
                                        action=action,
                                        comment=comment,
                                        delete=delete,
                                    )
                                    new_name = working_name if len(working_name) > 1 else working_name[0]
                                    result.messages.append(
                                        L_('The item "{name}" was renamed to "{new_name}".').format(
                                            name=old_name, new_name=new_name
                                        )
                                    )
        return result

    def rename(self, names: str | list[str], comment: str = "") -> None:
        """
        rename this item to item <names> (replace current names by names in the NAME list)
        """
        if isinstance(names, str):
            names = [names]
        for name in names:
            if name not in self.names:
                # verify new names do not exist
                fqname = CompositeName(self.fqname.namespace, self.fqname.field, name)
                if flaskg.storage.get_item(**fqname.query):
                    raise NameNotUniqueError(
                        L_("An item named {name} already exists in the namespace {namespace}.").format(
                            name=name, namespace=fqname.namespace
                        )
                    )
            if "/" in name:
                # if this is a subitem, verify all parent items exist
                _verify_parents(self, name, self.fqname.namespace, old_name=self.fqname.value)
        self._rename(names, comment, action=ACTION_RENAME)

    def delete(self, comment: str = "", do_subitems: bool = True) -> ItemDeletionResult:
        """
        delete this item
        """
        item_modified.send(current_app, fqname=self.fqname, action=ACTION_TRASH, data=self.rev.data, meta=self.meta)
        return self._rename(self.names, comment, action=ACTION_TRASH, delete=True, do_subitems=do_subitems)

    def revert(self, comment: str = "") -> tuple[str, int] | None:
        assert self.content

        meta = dict(self.meta)
        meta[TRASH] = False
        if not self.meta[NAME]:
            meta[NAME] = meta[NAME_OLD]

        result = self._save(meta, self.content.data, names=meta[NAME], action=ACTION_REVERT, comment=comment)

        # remove a possibly existing draft document stored before
        try:
            edit_utils = Edit_Utils(self)
            edit_utils.delete_draft()
            edit_utils.cursor_close()
        except Exception as err:
            logging.error(f"caught exception in deleting draft: {err}")

        return result

    def destroy(self, comment: str = "", destroy_item: bool = False, subitem_names: list = []) -> ItemDeletionResult:
        """
        If destroy_item is false destroy current revision; else destroy current item and
        any items passed in subitem_names.

        If ajax is true, call is from index view, else call is from item actions UI Destroy link.

        Return a list of messages and a list of destroyed names and alias names.
        """
        result = ItemDeletionResult()
        result.itemnames += self.names
        action = DESTROY_ALL if destroy_item else DESTROY_REV
        with self:  # close the data before its file gets destroyed
            item_modified.send(current_app, fqname=self.fqname, action=action, data=self.rev.data, meta=self.meta)
        if self.names:
            old_name = self.names if len(self.names) > 1 else self.names[0]
        else:
            old_name = self.meta[NAME_OLD][0]
        if destroy_item:
            # destroy complete item with all revisions, metadata, etc.
            self.rev.item.destroy_all_revisions()
            result.messages.append(L_('The item "{name}" was destroyed.').format(name=old_name))
            # destroy all subitems
            for subitem_name in subitem_names:
                first_name = subitem_name[0] if isinstance(subitem_name, list) else subitem_name
                item = Item.create(first_name, rev_id=CURRENT)
                old_name = subitem_name if len(subitem_name) > 1 else subitem_name[0]
                if flaskg.user.may.destroy(item.fqname):
                    item.rev.item.destroy_all_revisions()
                    result.messages.append(L_('The subitem "{name}" was destroyed.').format(name=old_name))
                    result.itemnames += item.names
                else:
                    result.messages.append(
                        L_('Error: The subitem "{name}" was not destroyed, permission denied.').format(name=old_name)
                    )
        else:
            # just destroy this revision
            self.rev.item.destroy_revision(self.rev.revid)
            result.messages.append(
                L_('Rev Number {rev_number} of the item "{name}" was destroyed.').format(
                    rev_number=self.meta[REV_NUMBER], name=old_name
                )
            )
        return result

    def modify(
        self,
        meta: dict[str, Any],
        data: str | bytes,
        comment: str = "",
        contenttype_guessed: str | None = None,
        **update_meta,
    ):
        meta = dict(meta)  # we may get a read-only dict-like, copy it
        # get rid of None values
        update_meta = {key: value for key, value in update_meta.items() if value is not None}
        meta.update(update_meta)
        return self._save(meta, data, contenttype_guessed=contenttype_guessed, comment=comment)

    class _ModifyForm(BaseModifyForm):
        """
        ModifyForm (the form used on +modify view), sans the content part.
        Combined dynamically with the ModifyForm of the Content subclass in
        Contentful.ModifyForm.

        Subclasses of Contentful should generally override this instead of
        ModifyForm.
        """

        meta_form = BaseMetaForm
        wikidict = (
            OptionalMultilineText.using(label=L_("Wiki Dict"))
            .with_properties(rows=ROWS_META, cols=COLS)
            .validated_by(DictValidator())
        )
        usergroup = (
            OptionalMultilineText.using(label=L_("User Group"))
            .with_properties(rows=ROWS_META, cols=COLS)
            .validated_by(GroupValidator())
        )
        meta_template = "modify_meta.html"

        def _load(self, item):
            """
            Load metadata and data from :item into :self. Used by
            BaseModifyForm.from_item.
            """
            meta = item.prepare_meta_for_modify(item.meta)
            # Default value of `policy` argument of Flatland.Dict.set's is
            # 'strict', which causes KeyError to be thrown when meta contains
            # meta keys that are not present in self['meta_form']. Setting
            # policy to 'duck' suppresses this behavior.
            if ACL not in meta:
                meta[ACL] = "None"
            self["meta_form"].set(meta, policy="duck")
            if meta[NAME][0].endswith("Dict"):
                try:
                    self[WIKIDICT].set(dict_to_str(item.meta[WIKIDICT]))
                except KeyError:
                    pass
            if meta[NAME][0].endswith("Group"):
                try:
                    user_group = "\r\n".join(item.meta[USERGROUP])
                    self[USERGROUP].set(user_group)
                except KeyError:
                    pass

            self["content_form"]._load(item.content)

        def _dump(self, item: Item) -> tuple[dict[str, Any], Any, str, str]:
            """
            Dump useful data out of :self. :item contains the old item and
            should not be the primary data source; but it can be useful in case
            the data in :self is not sufficient.

            :returns: a tuple (meta, data, contenttype_guessed, comment),
                      suitable as arguments of the same names to pass to
                      item.modify
            """
            # Merge original metadata with edited metadata to avoid losing fields
            # that are not present in the editor form
            meta = item.meta_filter(item.prepare_meta_for_modify(item.meta))
            meta.update(self["meta_form"].value)
            if item.name.endswith("Dict"):
                meta.update({WIKIDICT: str_to_dict(self[WIKIDICT].value)})
            if item.name.endswith("Group"):
                meta.update({USERGROUP: self[USERGROUP].value.splitlines()})
            data, contenttype_guessed = self["content_form"]._dump(item.content)
            comment = self["comment"].value
            return meta, data, contenttype_guessed, comment

    def do_show(
        self, revid: str, *, item_is_deleted: bool = False, item_may: dict[str, bool] | None = None
    ) -> ResponseBase | str:
        """
        Handle +show GET requests.
        """
        raise NotImplementedError

    def do_modify(self, *, item_may: dict[str, bool] | None = None) -> ResponseBase | str:
        """
        Handle +modify requests, both GET and POST.

        This method should be overridden in subclasses, providing polymorphic
        behavior for the +modify view.
        """
        raise NotImplementedError

    def _save(
        self,
        meta,
        data: str | bytes | None = None,
        names=None,
        action=ACTION_SAVE,
        contenttype_guessed: str | None = None,
        comment=None,
        overwrite=False,
        delete=False,
    ) -> tuple[str, int] | None:
        """
        Called by rename (delete calls rename), revert, modify (including first save), admin acl changes.

        Destroy is not processed here.
        Returns new revid and data size (ignored by most callers).
        """
        if isinstance(names, str):
            names = [names]
        backend = flaskg.storage
        storage_item = backend.get_item(**self.fqname.query)
        try:
            currentrev = storage_item.get_revision(CURRENT)
            contenttype_current = currentrev.meta.get(CONTENTTYPE)
        except KeyError:  # XXX was: NoSuchRevisionError:
            currentrev = None
            contenttype_current = None

        meta = dict(meta)  # we may get a read-only dict-like, copy it
        if flaskg.user.language:
            meta[LANGUAGE] = flaskg.user.language
        else:
            meta[LANGUAGE] = current_app.cfg.language_default

        if ACL in meta:
            # we treat this as nothing specified, so fallback to default
            if meta[ACL] == "None":
                meta.pop(ACL)
            # this is treated as a rule which matches nothing
            elif meta[ACL] == "Empty":
                meta[ACL] = ""
        # we store the previous (if different) and current item names into revision metadata
        # this is useful for deletes, rename history and backends that use item uids internally
        if self.fqname.field == NAME_EXACT:
            if names is None:
                if self.names and not meta.get(NAME):
                    # many tests do not pass a name
                    meta[NAME] = self.names
            else:
                meta[NAME] = names
        elif self.fqname.field == ITEMID and delete:
            # delete by itemid will display deleted item with flash message
            meta[NAME] = []

        if meta.get(NAMESPACE) is None:
            meta[NAMESPACE] = self.fqname.namespace

        if comment is not None:
            meta[COMMENT] = str(comment)

        if currentrev:
            current_names = currentrev.meta.get(NAME, [])
            new_names = meta.get(NAME, []) if delete is False else []
            deleted_names = set(current_names) - set(new_names)
            if deleted_names:  # some names have been deleted.
                meta[NAME_OLD] = current_names
                # if no names left, then set the trash
                if not new_names:
                    meta[TRASH] = True
                    meta[NAME] = None
            meta[REV_NUMBER] = currentrev.meta.get(REV_NUMBER, 0) + 1
        else:
            meta[REV_NUMBER] = 1

        if not overwrite and REVID in meta:
            # we usually want to create a new revision, thus we update parentid and remove the existing REVID
            meta[PARENTID] = currentrev.meta[REVID] if currentrev else meta[REVID]
            del meta[REVID]

        with ExitStack() as stack:
            if currentrev is not None:
                stack.enter_context(currentrev)
            if data is None:
                if currentrev is not None:
                    # we don't have (new) data, just copy the old one.
                    # a valid usecase of this is to just edit metadata.
                    # Read it into memory first: the fs store truncates the data file before
                    # reading it when the old dataid is reused for the new revision.
                    data = currentrev.data.read()
                else:
                    data = b""

            if isinstance(data, str):
                data = self.handle_variables(data, meta)
                charset = get_charset(meta[CONTENTTYPE])
                data = data.encode(charset)

            if isinstance(data, bytes):
                data = stack.enter_context(BytesIO(data))
            # a file passed in by the caller is closed by the caller
            fqname, new_meta = storage_item.store_revision(
                meta,
                data,
                overwrite=overwrite,
                action=str(action),
                contenttype_current=contenttype_current,
                contenttype_guessed=contenttype_guessed,
                return_meta=True,
                return_rev=True,
            )
            stack.enter_context(new_meta.revision)
            if currentrev is None:
                item_modified.send(current_app, fqname=fqname, action=action, new_data=data, new_meta=new_meta)
            else:
                item_modified.send(
                    current_app,
                    fqname=fqname,
                    action=action,
                    new_data=data,
                    new_meta=new_meta,
                    data=currentrev.data,
                    meta=currentrev.meta,
                )
        return new_meta[REVID], new_meta[SIZE]

    def handle_variables(self, data: str, meta) -> str:
        """Expand @VARIABLE@ in data, where variable is SIG, DATE, etc

        TODO: add a means for wiki admins and users to add custom variables.

        @param data: text of wikipage
        @param meta: meta of wikipage
        @rtype: string
        @return: new text of wikipage, variables replaced
        """
        if self.contenttype not in CONTENTTYPE_VARIABLES:
            return data
        if "@" not in data:
            return data
        if not request.path.startswith("/+modify"):
            return data
        if TEMPLATE in meta[TAGS]:
            return data

        logging.debug(f"handle_variable data: {data!r}")  # log only if necessary
        item_name = request.path.split("/", 2)[-1]
        signature = flaskg.user.name0 if flaskg.user.valid else request.remote_addr

        variables = {
            "PAGE": item_name,
            "ITEM": item_name,
            "TIMESTAMP": strftime("%Y-%m-%d %H:%M:%S %Z"),
            "TIME": f"<<DateTime({strftime('%Y-%m-%dT%H:%M:%SZ')})>>",
            "DATE": f"<<Date({strftime('%Y-%m-%dT%H:%M:%SZ')})>>",
            "ME": flaskg.user.name0,
            "USERNAME": signature,
            "USER": f"-- {signature}",
            "SIG": f"-- {signature} <<DateTime({strftime('%Y-%m-%dT%H:%M:%SZ')})>>",
        }

        email = flaskg.user.profile._meta.get("email", None)
        if email:
            obfuscated_email_address = encodeSpamSafeEmail(email)
            variables["MAILTO"] = f"<<MailTo({obfuscated_email_address})>>"
            variables["EMAIL"] = f"<<MailTo({email})>>"
        else:
            # penalty for not being logged in is a mangled variable,
            # else next user to save item may accidentally reveal his email address
            variables["MAILTO"] = "@ EMAIl@"
            variables["EMAIL"] = "@ MAILTO@"

        for name in variables:
            try:
                data = data.replace(f"@{name}@", variables[name])
            except UnicodeError:
                logging.warning(f"handle_variables: UnicodeError! name: {name!r} value: {variables[name]!r}")
        return data

    @property
    def subitem_prefixes(self):
        """
        Return the possible prefixes for subitems.
        """
        names = self.names
        return [name + "/" if name else "" for name in names]

    @property
    def name_old_subitem_prefixes(self):
        """
        Return the possible prefixes for subitems using name_old value for deleted items.
        """
        names = self.meta[NAME_OLD]
        return [name + "/" for name in names]

    def get_prefix_match(self, name, prefixes):
        """
        returns the prefix match found.
        """
        for prefix in prefixes:
            if name.startswith(prefix):
                return prefix

    def get_subitem_revs(self):
        """
        Create a list of subitems of this item.

        Subitems are in the form of storage Revisions.

        trick: an item of empty name can be considered as "virtual root item"
        that has all wiki items as sub items, but deleted items have empty names.

        If item is trashed we must query name_old field to avoid processing all items.
        """
        query = Term(NAMESPACE, self.fqname.namespace)

        if self.names:
            query = And([query, Or([Prefix(NAME_EXACT, prefix) for prefix in self.subitem_prefixes])])
        elif self.meta.get(TRASH, False):
            query = And([query, Or([Prefix(NAME_OLD, prefix) for prefix in self.name_old_subitem_prefixes])])
        revs = flaskg.storage.search(query, sortedby=NAME_EXACT, limit=None)
        return revs

    def make_flat_index(
        self, subitems: Iterable[MetaData], isglobalindex: bool = False
    ) -> tuple[list[IndexEntry], list[IndexEntry]]:
        """
        Create two IndexEntry lists - ``dirs`` and ``files`` - from a list of
        subitems.

        Direct subitems are added to the ``files`` list.

        For indirect subitems, its ancestor which is a direct subitem is added
        to the ``dirs`` list. Supposing current index root is 'foo' and when
        'foo/bar/la' is encountered, 'foo/bar' is added to ``dirs``.

        The direct subitem need not exist.

        When both a subitem itself and some of its subitems are in the subitems
        list, it appears in both ``files`` and ``dirs``.

        :param isglobalindex: True if the query is for global indexes.
        """
        prefixes = [""] if isglobalindex else self.subitem_prefixes
        files: list[IndexEntry] = []
        dirs: list[IndexEntry] = []
        added_dir_relnames: set[CompositeName] = set()
        for rev in subitems:
            if rev[NAMESPACE] == NAMESPACE_USERPROFILES:
                continue
            fullnames = rev[NAME]
            for fullname in fullnames:
                prefix = self.get_prefix_match(fullname, prefixes)
                if prefix is None:
                    continue
                fullname_fqname = CompositeName(rev[NAMESPACE], NAME_EXACT, fullname)
                relname = fullname[len(prefix) :]
                if "/" in relname:
                    # Search for the ancestor of current item. E.g. assuming the index root is 'foo' and
                    # the current item (`rev`) is 'foo/bar/lorem/ipsum', 'foo/bar/lorem' will be found.
                    direct_relname = relname.rpartition("/")[0]
                    direct_relname_fqname = CompositeName(rev[NAMESPACE], NAME_EXACT, direct_relname)
                    if direct_relname_fqname not in added_dir_relnames:
                        added_dir_relnames.add(direct_relname_fqname)
                        direct_fullname = prefix + direct_relname
                        direct_fullname_fqname = CompositeName(rev[NAMESPACE], NAME_EXACT, direct_fullname)
                        dirs.append(IndexEntry(direct_relname, direct_fullname_fqname, {}))
                mini_meta = {key: rev[key] for key in (CONTENTTYPE, ITEMTYPE, SIZE, MTIME, REV_NUMBER, NAMESPACE)}
                if TAGS in rev and rev[TAGS]:
                    mini_meta[TAGS] = rev[TAGS]
                mini_meta[USERID] = rev.get(USERID, "")
                mini_meta[ADDRESS] = rev.get(ADDRESS, "") if current_app.cfg.show_hosts else ""
                files.append(IndexEntry(relname, fullname_fqname, mini_meta))
        files = sorted(files, key=lambda x: x[1])  # default namespace items are on top
        return dirs, files

    def build_index_query(self, startswith=None, selected_groups=None, isglobalindex=False):
        """
        Builds a query string that can be passed to the storage search engine.

        Input:
           startswith: build query to select items that begin with the specified substring,
                       or None if unconstrained.
           selected_groups: ???
           isglobalindex: ???

        Output:
          Returns a whoosh.query.Prefix object for the input parameters,
          or a NullQuery matching nothing when the item has no subitem
          prefixes (e.g. an index rooted at an itemid that matches nothing).
        """
        if not isglobalindex and not self.subitem_prefixes:
            # an item addressed by something other than a name, such as a
            # nonexistent itemid, has no names and thus no subitem prefixes;
            # no stored item can be one of its subitems
            return NullQuery()
        prefix = "" if isglobalindex else self.subitem_prefixes[0]
        if startswith:
            query = Prefix(NAME_EXACT, prefix + startswith) | Prefix(NAME_EXACT, prefix + startswith.swapcase())
        else:
            query = Prefix(NAME_EXACT, prefix)

        if selected_groups:
            selected_groups = set(selected_groups)
            has_unknown = UNKNOWN_ITEM_GROUP in selected_groups
            if has_unknown:
                selected_groups.remove(UNKNOWN_ITEM_GROUP)
            ct_query = _build_contenttype_query(selected_groups)
            if has_unknown:
                ct_query |= Not(_build_contenttype_query(content_registry.groups))
            query &= ct_query

        return query

    def get_index(self, startswith=None, selected_groups=None, regex=None, short=False):
        """
        Get index enties for descendents of the matching items

        Input:
           startswith: select items whose names begin with the specifiedi
                       substring, or None if unconstrained
           selected_groups: ???

        Output:
           Returns two IndexEntry (i.e., collections.namedtuple) arrays:
             - one for "files" (direct descendents that do not contain any descendents)
             - one for "dirs" (direct descendents that also contain descendents)
        """
        fqname = self.fqname
        idx_name = LATEST_META if short else LATEST_REVS
        isglobalindex = not fqname.value or fqname.value == NAMESPACE_ALL
        query = self.build_index_query(startswith, selected_groups, isglobalindex)
        namespaced = not fqname.value.startswith(NAMESPACE_ALL + "/") and fqname.value != NAMESPACE_ALL
        if query == Prefix(NAME_EXACT, ""):
            # An empty prefix matches every name; whoosh would expand it to an OR of all names in the index.
            # Items without a name contribute nothing to the index lists anyway, so do not query names at all.
            query = Term(NAMESPACE, fqname.namespace) if namespaced else Every()
        elif namespaced:
            query = Term(NAMESPACE, fqname.namespace) & query
        revs = flaskg.storage.search_meta(query, idx_name=idx_name, sortedby=NAME_EXACT, limit=None, regex=regex)
        return self.make_flat_index(revs, isglobalindex)


class Contentful(Item):
    """
    Base class for Item subclasses that have content.
    """

    @property
    def ModifyForm(self):
        class C(self._ModifyForm):
            content_form = self.content.ModifyForm

        C.__name__ = "ModifyForm"
        return C


@register
class Default(Contentful):
    """
    A "conventional" wiki item.
    """

    itemtype = ITEMTYPE_DEFAULT
    display_name = L_("Default")
    description = L_("Wiki item")
    order = -10

    def _do_modify_show_templates(self):
        # call this if the item is still empty
        rev_ids = []
        item_templates = self.content.get_templates(self.contenttype)
        if not item_templates:
            return redirect(
                url_for(
                    "frontend.modify_item",
                    item_name=self.fqname,
                    itemtype=self.itemtype,
                    contenttype=self.contenttype,
                    template="",
                    may=None,
                )
            )
        return render_template(
            "modify_select_template.html",
            item=self,
            item_name=self.name,
            fqname=self.fqname,
            itemtype=self.itemtype,
            rev=self.rev,
            contenttype=self.contenttype,
            templates=item_templates,
            first_rev_id=rev_ids and rev_ids[0],
            last_rev_id=rev_ids and rev_ids[-1],
            meta_rendered="",
            data_rendered="",
            may=None,
        )

    @override
    def do_show(
        self, revid: str, *, item_is_deleted: bool = False, item_may: dict[str, bool] | None = None
    ) -> ResponseBase | str:
        """
        Display an item. If this is not the current revision, page content will be
        prefaced with links to the next-rev and prior-rev.
        """
        rev_navigation_ids_dates = rev_navigation.prior_next_revs(revid, self.meta[ITEMID])
        # create extra meta tags for use by web crawlers
        html_head_meta = {}
        if TAGS in self.meta and self.meta[TAGS]:
            html_head_meta["keywords"] = ", ".join(self.meta[TAGS])
        if SUMMARY in self.meta and self.meta[SUMMARY]:
            html_head_meta["description"] = self.meta[SUMMARY]
        context = RenderContext(
            allow_style_attributes=current_app.cfg.allow_style_attributes, convert_inline_style=True, use_nonces=True
        )
        markup = self.content.render_data(context)
        return render_template(
            "show.html",
            item=self,
            item_name=self.name,
            fqname=self.fqname,
            title=unquote(self.name),
            rev=self.rev,
            contenttype=self.contenttype,
            rev_navigation_ids_dates=rev_navigation_ids_dates,
            data_rendered=safe_markup(markup),
            css_classes=context.css_classes,
            html_head_meta=html_head_meta,
            item_is_deleted=item_is_deleted,
            may=item_may,
        )

    def doc_link(self, content_name, link_text):
        """
        Return a path to a help item in user's preferred language.

        :param content_name: markup name of item being edited: moin, markdown, creole, rst...
        :param link_text: unchanged or replaced by alert message
        :return: path to help, link text
        """
        query = And([Term(NAMESPACE, "help-" + flaskg.user.language), Term(NAME_EXACT, content_name)])
        results = list(flaskg.storage.search_meta(query, idx_name=LATEST_REVS, limit=None))
        if results:
            return url_for_item(f"/help-{flaskg.user.language}/{content_name}"), link_text
        else:
            return url_for_item(f"/help-en/{content_name}"), _("Alert wiki admin that help items are not loaded")

    def meta_changed(self, meta: MetaData) -> bool:
        """
        Return true if user changed any of the following meta data:
            comment, ACL, summary, tags, names, extra_meta wikidict, usergroup
        """
        if request.values.get(COMMENT):
            return True
        if request.values.get("meta_form_acl") != meta.get(ACL, "None"):
            return True
        if request.values.get("meta_form_summary") != meta.get(SUMMARY, None):
            return True

        if meta[NAME][0].endswith("Group"):
            try:
                new = request.values.get(USERGROUP).splitlines()
            except KeyError:
                new = None
            old = meta.get(USERGROUP, None)
            if new != old:
                return True

        if meta[NAME][0].endswith("Dict"):
            new = request.values.get(WIKIDICT)
            new = str_to_dict(new)
            old = meta.get(WIKIDICT, None)
            if new != old:
                return True

        # change in 'names'?
        new_names = split_string(request.values.get("meta_form_name", ""))
        if not contain_identical_values(new_names, meta.get(NAME, [])):
            return True

        # change in 'tags'?
        new_tags = split_string(request.values.get("meta_form_tags", ""))
        if not contain_identical_values(new_tags, meta.get(TAGS, [])):
            return True

        return False

    @override
    def do_modify(self, *, item_may: dict[str, bool] | None = None) -> ResponseBase | str:
        if isinstance(self.content, NonExistentContent) and not flaskg.user.may.create(self.fqname):
            abort(
                403,
                description=" "
                + _('You do not have permission to create the item named "{name}".').format(name=self.name),
            )

        method = request.method
        if method in ["GET", "HEAD"]:
            if isinstance(self.content, NonExistentContent):
                start, end, matches = find_matches(self.fqname)
                similar_names = sorted(matches.keys())
                return render_template(
                    "modify_select_contenttype.html",
                    fqname=self.fqname,
                    item_name=self.name,
                    itemtype=self.itemtype,
                    group_names=content_registry.group_names,
                    groups=content_registry.groups,
                    similar_names=similar_names,
                )

        item = self
        flaskg.edit_utils = edit_utils = Edit_Utils(self)

        def make_previews(
            item: Item, data: bytes | str | None, css_classes: dict[str, str]
        ) -> tuple[list[PreviewDiffItem] | None, str | None]:
            if data is None:
                # TODO: make preview button inactive for empty items, see #1539
                flash(_("No preview available for empty items."), "error")
                return None, None

            with Item.create(self.fqname.fullname, rev_id=CURRENT, contenttype=self.contenttype) as old_item:
                if isinstance(item.content, Text):
                    old_text = old_item.content.data
                    old_text = Text(old_item.contenttype, item=old_item).data_storage_to_internal(old_text)
                    preview_diffs = [
                        (d[0], safe_markup(d[1]), d[2], safe_markup(d[3])) for d in html_diff(old_text, data)
                    ]
                else:
                    preview_diffs = None
                render_context = RenderContext(
                    preview=data,
                    allow_style_attributes=current_app.cfg.allow_style_attributes,
                    css_classes=css_classes,
                    convert_inline_style=True,
                    use_nonces=True,
                )
                preview_rendered = item.content.render_data(render_context)
                return preview_diffs, preview_rendered

        preview_supported = isinstance(item.content, Text)

        # these will be updated if user has clicked Preview
        preview_diffs = preview_rendered = None
        css_classes: dict[str, str] = {}

        if request.values.get("cancel"):
            edit_utils.delete_draft()
            if current_app.cfg.edit_locking_policy == LOCK:
                edit_utils.unlock_item(cancel=True)
            edit_utils.cursor_close()
            return redirect(url_for_item(**self.fqname.split))

        if current_app.cfg.edit_locking_policy == LOCK:
            locked, msg = edit_utils.lock_item()
            if msg:
                flash(msg, "info")
            if not locked == LOCKED:
                # edit locking policy is True and someone else has file locked
                edit_utils.cursor_close()
                return redirect(url_for_item(self.fqname))
        elif method in ["GET", "HEAD"]:
            # if there is not a draft row, create one to aid in conflict detection
            edit_utils.put_draft(None, overwrite=False)

        if isinstance(self.rev, DummyRev):
            template_name = request.values.get(TEMPLATE)
            if template_name is None:
                edit_utils.cursor_close()
                return self._do_modify_show_templates()
            # template_name == '' when user chooses "create item from scratch"
            elif template_name:
                item = Item.create(template_name)
                form = self.ModifyForm.from_item(item)
                # replace template name with new item name and remove TEMPLATE tag
                form["meta_form"]["name"] = self.name
                form["meta_form"]["tags"].remove(TEMPLATE)
            else:
                form = self.ModifyForm.from_item(item)
        else:
            form = self.ModifyForm.from_item(item)

        if method == "POST":
            # special handling for *Draw items
            if isinstance(self.content, Draw):
                try:
                    self.content.handle_post()
                except AccessDenied:
                    edit_utils.cursor_close()
                    abort(403)
                else:
                    edit_utils.cursor_close()
                    return redirect(url_for_item(**self.fqname.split))

            form = self.ModifyForm.from_request(request)
            meta, data, contenttype_guessed, comment = form._dump(self)
            is_text_upload = True
            if data is not None:

                # werkzeug may return form data using type tempfile.SpooledTemporaryFile (issue 1974)
                if isinstance(data, IOBase) or hasattr(data, "read"):
                    data = data.read()

                # decode text content we may have received in binary form
                # but only if it looks like text (or we don't know the type)
                is_text_upload = not contenttype_guessed or contenttype_guessed.startswith("text/")
                if is_text_upload and isinstance(data, bytes) and isinstance(self.content, Text):
                    encoding = "utf-8"
                    if contenttype_guessed:
                        if m := re.search("charset=(.+?)($|;)", contenttype_guessed):
                            encoding = m.group(1)
                    try:
                        data = str(data, encoding)
                    except ValueError:
                        flash(_("Invalid data content received. Expecting text content."), "error")
                        data = ""

                if not isinstance(data, (bytes, str)):
                    abort(422, description="invalid content")

            state = dict(fqname=self.fqname, itemid=meta.get(ITEMID), meta=meta)
            if form.validate(state):
                if request.values.get("preview"):
                    if not preview_supported:
                        # we don't expect to reach this code under normal circumstances;
                        # drop out in case preview was requested via use of a manually constructed url
                        abort(400, description="Preview not supported")
                    # user has clicked Preview button, create diff and rendered item
                    edit_utils.put_draft(data if isinstance(data, str) else None)
                    # prepare data previews
                    preview_diffs, preview_rendered = make_previews(item, data, css_classes)
                    # update content form text data if data originated from a file upload
                    if data and form["content_form"]["data_file"] and "data_text" in form["content_form"]:
                        form["content_form"]["data_text"] = data
                else:
                    # user clicked OK/Save button, check for conflicts,
                    if self.contenttype and "charset" in self.contenttype:
                        draft, draft_data = edit_utils.get_draft()
                        if draft:
                            # will always be a draft for normal users,
                            # but bot (as in load testing) may post without prior get
                            u_name, i_id, i_name, rev_number, save_time, rev_id = draft
                            if not rev_id == "new-item":
                                with Item.create(
                                    self.fqname.fullname, rev_id=rev_id, contenttype=self.contenttype
                                ) as original_item:
                                    charset = get_charset(original_item.contenttype)
                                    original_text = original_item.rev.data.read().decode(charset)
                            else:
                                original_text = ""
                            if original_text == data and not self.meta_changed(item.meta):
                                flash(_("Nothing changed, nothing saved."), "info")
                                edit_utils.delete_draft()
                                if current_app.cfg.edit_locking_policy == LOCK:
                                    edit_utils.unlock_item(cancel=True)
                                edit_utils.cursor_close()
                                return redirect(url_for_item(**self.fqname.split))

                            if rev_id != self.meta.get(REVID, "new-item"):
                                # we have conflict - someone else has saved item since this edit started,
                                # create and save 3-way diff,
                                # give user error message to fix it
                                with Item.create(
                                    self.fqname.fullname, rev_id=CURRENT, contenttype=self.contenttype
                                ) as saved_item:
                                    charset = get_charset(saved_item.contenttype)
                                    saved_text = saved_item.content.data.decode(charset)
                                data3 = diff3.text_merge(original_text, saved_text, data)
                                data = data3
                                comment = _("CONFLICT ") + comment or ""
                                flash(
                                    _("An edit conflict has occurred. Modify this item again to resolve conflicts."),
                                    "error",
                                )

                    # save the new revision, unlock, delete draft
                    contenttype_qs = request.values.get("contenttype")
                    if not is_text_upload and contenttype_guessed:
                        contenttype_qs = contenttype_guessed
                    try:
                        self.modify(meta, data, comment, contenttype_guessed, **{CONTENTTYPE: contenttype_qs})
                    except AccessDenied:
                        edit_utils.cursor_close()
                        abort(403)
                    else:
                        edit_utils.delete_draft()
                        if current_app.cfg.edit_locking_policy == LOCK:
                            locked_msg = edit_utils.unlock_item()
                            if locked_msg:
                                logging.error(f"Item saved but locked by someone else: {self.fqname!r}")
                                flash(locked_msg, "info")
                        edit_utils.cursor_close()
                        return redirect(url_for_item(**self.fqname.split))

        # prepare to show modify.html form, request is either +Modify GET or
        # Preview (Save and Cancel processing complete)
        help = CONTENTTYPES_HELP_DOCS[self.contenttype]
        if isinstance(help, tuple):
            help = self.doc_link(*help)
        if flaskg.user.valid and EDIT_ROWS in flaskg.user.profile._meta:
            edit_rows = str(flaskg.user.profile._meta[EDIT_ROWS])
        else:
            edit_rows = str(flaskg.user.profile._defaults[EDIT_ROWS])
        draft_data = None
        if not request.values.get("preview"):
            # request is +Modify GET, check for abandoned draft
            draft, draft_data = edit_utils.get_draft()
            if draft:
                u_name, i_id, i_name, rev_number, save_time, rev_id = draft
                if save_time:
                    # if draft revid = current: you may recover a saved draft by clicking load draft button
                    # if draft revid != current: an old draft is available, loading it will create a conflict
                    # that  must be merged manually
                    interval, number = show_time.duration(time() - save_time)
                    if self.rev.meta.get(REVID, "new-item") == rev_id:
                        flash(
                            L_(
                                "You may recover your draft saved {number} {interval} "
                                "ago by clicking the 'Load Draft' button."
                            ).format(number=number, interval=interval),
                            "info",
                        )
                    else:
                        flash(
                            L_(
                                "Your draft saved {number} {interval} ago is outdated, click 'Cancel' to discard "
                                "or 'Load Draft', then 'Save' to merge conflicting updates."
                            ).format(number=number, interval=interval),
                            "error",
                        )

        if current_app.cfg.edit_locking_policy == LOCK:
            # we pass lock_duration so javascript can show alert before timer expires
            lock_duration = current_app.cfg.edit_lock_time * 60
        else:
            lock_duration = None
        edit_utils.cursor_close()
        # enable sidebar themes to show OK, Preview, Cancel buttons that do not scroll off display
        is_modify_text = True if "text" in self.contenttype else False
        # if request is +modify GET we show modify form, else if POST Preview
        # we show modify form + diff + rendered item
        return render_template(
            "modify.html",
            fqname=self.fqname,
            item_name=self.name,
            item=self,
            rows_meta=str(ROWS_META),
            cols=str(COLS),
            form=form,
            search_form=None,
            help=help,
            preview_supported=preview_supported,
            preview_diffs=preview_diffs or "",
            preview_rendered=preview_rendered or "",
            css_classes=css_classes,
            edit_rows=edit_rows,
            is_modify_text=is_modify_text,
            draft_data=draft_data,
            lock_duration=lock_duration,
            tuple=tuple,
            may=item_may,
        )


@register
class Userprofile(Item):
    """
    Currently userprofile is implemented as a contenttype. This is a stub of an
    itemtype implementation of userprofile.
    """

    itemtype = ITEMTYPE_USERPROFILE
    display_name = L_("User profile")
    description = L_("User profile item (not implemented yet!)")


# Day items named like the MonthCalendar macro names them (BasePage/yyyy-mm-dd).
DATE_ITEM_RE = re.compile(r"/(\d{4,})-\d\d-\d\d$")
# How many years away from now the date of a nonexistent day item may be
# for it to get the full "item not found" page.
DATE_ITEM_MAX_YEARS = 2


def is_far_away_date_item(name: str) -> bool:
    """
    Is <name> a day item name (as the MonthCalendar macro links them) with a year far away from now?

    Crawlers walk lots of those, mostly harvested from calendars with month/year navigation
    (like the one moin 1.9 had), and each nonexistent one used to cost a full page rendering.
    """
    match = DATE_ITEM_RE.search(name)
    if match is None:
        return False
    year = match.group(1)
    # check the length first: int() refuses strings with thousands of digits
    return len(year) > 4 or abs(int(year) - gmtime().tm_year) > DATE_ITEM_MAX_YEARS


@register
class NonExistent(Item):
    """
    A dummy Item for nonexistent items (when modifying, a nonexistent item with
    undetermined itemtype)
    """

    itemtype = ITEMTYPE_NONEXISTENT
    shown = False

    def _convert(self, doc):
        abort(404)

    @override
    def do_show(
        self, revid: str, *, item_is_deleted: bool = False, item_may: dict[str, bool] | None = None
    ) -> Response:
        # First, check if the current user has the required privileges
        if flaskg.user.may.create(self.fqname):
            content = self._select_itemtype()
        elif is_far_away_date_item(self.name):
            # nobody can create it here, so this is no broken link a human would want to follow
            # up on - just answer cheaply, without rendering a whole page.
            return Response(_("Item not found or access denied"), 404, mimetype="text/plain")
        else:
            content = render_template("show_nonexistent.html", item_name=self.name, fqname=self.fqname)
        return Response(content, 404)

    @override
    def do_modify(self, *, item_may: dict[str, bool] | None = None) -> ResponseBase | str:
        # First, check if the current user has the required privileges
        if not flaskg.user.may.create(self.fqname):
            abort(403)
        return self._select_itemtype()

    def _select_itemtype(self):
        """
        creating a new item:

            Default - Wiki item
            Blog - Blog item
            Blog entry - Blog entry item

        Blogs are broken.

        If you want to work on blogs, create a new branch and revert the change made on or about 2017-07-04:
        """
        # if this is a subitem, verify all parent items exist
        try:
            _verify_parents(self, self.name, self.meta[NAMESPACE])
        except MissingParentError as e:
            flash(str(e), "error")
            form = CreateItemForm().from_defaults()
            form["target"] = self.fqname.fullname
            return render_template("create_new_item.html", fqname=self.fqname, form=form)

        # verify name meets standards
        try:
            validate_name(self.meta, None)
        except NameNotValidError:
            # a flash message has already been created
            form = CreateItemForm().from_defaults()
            form["target"] = self.fqname.fullname
            return render_template("create_new_item.html", fqname=self.fqname, form=form)

        start, end, matches = find_matches(self.fqname)
        similar_names = sorted(matches.keys())
        return render_template(
            "modify_select_contenttype.html",
            fqname=self.fqname,
            item_name=self.name,
            itemtype="default",  # create a normal wiki item
            group_names=content_registry.group_names,
            groups=content_registry.groups,
            similar_names=similar_names,
        )

    @override
    def rename(self, names: str | list[str], comment: str = "") -> None:
        # pointless for non-existing items
        pass

    @override
    def delete(self, comment: str = "", do_subitems: bool = True, ajax: bool = False) -> tuple[list, list]:
        # pointless for non-existing items
        return [], []

    @override
    def revert(self, comment: str = "") -> tuple[str, int] | None:
        # pointless for non-existing items
        return None

    @override
    def destroy(
        self, comment: str = "", destroy_item: bool = False, subitem_names: list = [], ajax: bool = False
    ) -> tuple[list[str], list[str]]:
        # pointless for non-existing items
        return [], []


load_package_modules(__name__, __path__)
