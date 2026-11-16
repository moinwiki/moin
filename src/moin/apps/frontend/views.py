# Copyright: 2012 MoinMoin:CheerXiao
# Copyright: 2003-2013 MoinMoin:ThomasWaldmann
# Copyright: 2011 MoinMoin:AkashSinha
# Copyright: 2011 MoinMoin:ReimarBauer
# Copyright: 2008 MoinMoin:FlorianKrupicka
# Copyright: 2010 MoinMoin:DiogenesAugusto
# Copyright: 2001 Richard Jones <richard@bizarsoftware.com.au>
# Copyright: 2001 Juergen Hermann <jh@web.de>
# Copyright: 2023-2026 MoinMoin:UlrichB
# License: GNU GPL v2 (or any later version), see LICENSE.txt for details.

"""
MoinMoin - Frontend views

Views that render the pages and actions a typical wiki user sees.
"""

from __future__ import annotations

from typing import Any, TYPE_CHECKING

import os
import re
import time
import uuid
import mimetypes
import json
import threading
import urllib.request
import urllib.parse
import urllib.error

from ast import literal_eval
from io import BytesIO
from datetime import datetime
from datetime import timezone
from collections import namedtuple
from functools import wraps, partial
from itertools import chain

from werkzeug.exceptions import BadRequest
from werkzeug.utils import secure_filename

from flask import Blueprint, Response
from flask import request, url_for, flash, make_response, redirect, abort, jsonify, session
from flask_babel import format_datetime
from flask_theme import get_themes_list

from flatland import Form
from flatland.validation import Validator

from jinja2 import TemplateNotFound

from markupsafe import Markup

import pytz

from whoosh import sorting
from whoosh.index import LockError
from whoosh.query import Term, Prefix, And, Or, Not, DateRange
from whoosh.query.qcore import QueryError, TermNotFound
from whoosh.analysis import StandardAnalyzer

from moin import current_app, flaskg, log
from moin.constants.contenttypes import *  # noqa
from moin.constants.forms import WIDGET_HIDDEN
from moin.constants.itemtypes import ITEMTYPE_DEFAULT, ITEMTYPE_NONEXISTENT
from moin.constants.keys import *  # noqa
from moin.constants.misc import FLASH_REPEAT
from moin.constants.namespaces import *  # noqa
from moin.constants.rights import SUPERUSER
from moin.converters import default_registry as reg
from moin.forms import (
    Boolean,
    OptionalText,
    RequiredText,
    YourEmail,
    RequiredPassword,
    Checkbox,
    # InlineCheckbox,
    Select,
    Names,
    Tags,
    Natural,
    Hidden,
    MultiSelect,
    Enum,
    Subscriptions,
    Quicklinks,
    RadioChoice,
    validate_name,
    NameNotValidError,
)
from moin.i18n import _, L_
from moin.items import (
    BaseChangeForm,
    Item,
    ItemDeletionResult,
    NonExistent,
    NameNotUniqueError,
    MissingParentError,
    FieldNotUniqueError,
    CreateItemForm,
    find_matches,
)
from moin.items.content import content_registry, conv_serialize
from moin.search import SearchForm
from moin.search.analyzers import item_name_analyzer
from moin.security.csp import add_csp_headers
from moin.signalling import item_displayed, item_modified
from moin.storage.middleware.exceptions import AccessDenied
from moin.storage.middleware.validation import validate_data
from moin.themes import render_template, contenttype_to_class, get_editor_info
from moin.user import create_user, normalize_username, search_users, User
from moin.utils import crypto, rev_navigation, show_time, utcfromtimestamp
from moin.utils.crypto import make_uuid, hash_hexdigest
from moin.utils.interwiki import url_for_item
from moin.utils.markup import safe_markup
from moin.utils.mime import Type, type_moin_document
from moin.utils.mimetype import MimeType
from moin.utils.names import CompositeName, gen_fqnames, split_fqname
from moin.utils.render import RenderContext
from moin.utils.tree import html, docbook, xlink, xml

if TYPE_CHECKING:
    from werkzeug.wrappers import Response as ResponseBase

logger = log.getLogger(__name__)

cspreport_logger = log.getLogger("cspreport")

jfu_server_lock = threading.Lock()

frontend = Blueprint("frontend", __name__)


@frontend.route("/")
def show_root():
    item_name = current_app.cfg.root_mapping.get(NAMESPACE_DEFAULT, current_app.cfg.default_root)
    return redirect(url_for_item(item_name))


@frontend.route("/robots.txt")
def robots():
    return Response(
        """\
User-agent: *
Crawl-delay: 20
Disallow: /+admin/
Disallow: /+ajaxdelete/
Disallow: /+ajaxdestroy/
Disallow: /+ajaxmodify/
Disallow: /+ajaxsubitems/
Disallow: /+backrefs/
Disallow: /+bookmark
Disallow: /+content/
Disallow: /+convert/
Disallow: /+create/
Disallow: /+delete/
Disallow: /+destroy/
Disallow: /+diff/
Disallow: /+diffraw/
Disallow: /+dom/
Disallow: /+download/
Disallow: /+feed
Disallow: /+forwardrefs/
Disallow: /+get/
Disallow: /+highlight
Disallow: /+history
Disallow: /+index
Disallow: /+indexable/
Disallow: /+jfu-server/
Disallow: /+login
Disallow: /+logout
Disallow: /+lookup
Disallow: /+lostpass
Disallow: /+meta/
Disallow: /+modify/
Disallow: /+mychanges
Disallow: /+new
Disallow: /+orphans
Disallow: /+quicklink/
Disallow: /+recoverpass
Disallow: /+register
Disallow: /+rename/
Disallow: /+revert/
Disallow: /+search
Disallow: /+show/
Disallow: /+similar_names/
Disallow: /+sitemap/
Disallow: /+slideshow/
Disallow: /+subscribe/
Disallow: /+tags
Disallow: /+usersettings
Disallow: /+verifyemail
Disallow: /+wanteds
Allow: /
""",
        mimetype="text/plain",
    )


@frontend.route("/all")
def global_views():
    """
    Provides a link to all the global views.
    """
    return render_template("all.html", title_name=_("Global Views"), fqname=CompositeName("all", NAME_EXACT, ""))


@frontend.route("/+blank")
def show_blank():
    """
    Show a blank page, e.g. as a result of a password reset. Usually an additional flash message is also shown.
    """
    return render_template("blank.html", title_name="MoinWiki")


class LookupForm(Form):
    name = OptionalText.using(label="name")
    name_exact = OptionalText.using(label="name_exact")
    itemid = OptionalText.using(label="itemid")
    revid = OptionalText.using(label="revid")
    userid = OptionalText.using(label="userid")
    language = OptionalText.using(label="language")
    itemlinks = OptionalText.using(label="itemlinks")
    itemtransclusions = OptionalText.using(label="itemtransclusions")
    refs = OptionalText.using(label="refs")
    tags = Tags.using(optional=True).using(label="tags")
    # history = InlineCheckbox.using(label=L_("search also in non-current revisions"))
    submit_label = L_("Lookup")


def analyze(analyzer, text):
    return [token.text for token in analyzer(text, mode="index")]


@frontend.route("/+lookup", methods=["GET", "POST"])
def lookup():
    """
    lookup is like search, but it only deals with specific fields that identify
    an item / revision. no query string parsing.

    for uuid fields, it performs a prefix search, so you can just give the
    first few digits. same is done for name_exact field.
    if you give a complete uuid or you do a lookup via the name field, it
    will use a simple search term.
    for one result, it directly redirects to the item/revision found.
    for none or multipe results, a result page is shown.

    usually this is used for links with a query string, like:
    /+lookup?itemid=123cba  (prefix match on itemid 123cba.......)
    /+lookup?revid=c0ddcda9a092499c92920cc4a9b11704  (full uuid simple term match)
    /+lookup?name_exact=FooBar/  (prefix match on name_exact FooBar/...)

    When giving history=1 it will use the all revisions index for lookup.
    """
    status = 200
    title_name = _("Lookup")
    # TAGS might be there multiple times, thus we need multi:
    lookup_form = LookupForm.from_flat(request.values.items(multi=True))
    valid = lookup_form.validate()
    if valid:
        history = bool(request.values.get("history"))
        idx_name = ALL_REVS if history else LATEST_REVS
        terms = []
        for key in [NAME, NAME_EXACT, ITEMID, REVID, USERID, LANGUAGE, TAGS, ITEMLINKS, ITEMTRANSCLUSIONS, "refs"]:
            value = lookup_form[key].value
            if value:
                if key in [ITEMID, REVID, USERID] and len(value) < crypto.UUID_LEN or key in [NAME_EXACT]:
                    term = Prefix(key, value)
                elif key == "refs":
                    term = Or([Term(ITEMLINKS, value), Term(ITEMTRANSCLUSIONS, value)])
                elif key == TAGS:
                    term = And([Term(TAGS, v.value) for v in lookup_form[key]])
                else:
                    term = Term(key, value)
                terms.append(term)
        if terms:
            LookupEntry = namedtuple("LookupEntry", "name revid")
            name = lookup_form[NAME].value
            name_exact = lookup_form[NAME_EXACT].value or ""
            q = And(terms)
            with flaskg.storage.indexer.ix[idx_name].searcher() as searcher:
                flaskg.clock.start("lookup")
                results = searcher.search(q, limit=100)
                flaskg.clock.stop("lookup")
                lookup_results = []
                for result in results:
                    analyzer = item_name_analyzer()
                    lookup_results += [
                        LookupEntry(n, result[REVID])
                        for n in result[NAME]
                        if not name or name.lower() in analyze(analyzer, n)
                        if n.startswith(name_exact)
                    ]

                if len(lookup_results) == 1:
                    result = lookup_results[0]
                    rev = result.revid if history else CURRENT
                    url = url_for(".show_item", item_name=result.name, rev=rev)
                    return redirect(url)
                else:
                    flaskg.clock.start("lookup render")
                    html = render_template(
                        "lookup.html", title_name=title_name, lookup_form=lookup_form, results=lookup_results
                    )
                    flaskg.clock.stop("lookup render")
                    if not lookup_results:
                        status = 404
                    return Response(html, status)
    html = render_template("lookup.html", title_name=title_name, lookup_form=lookup_form)
    return Response(html, status)


@frontend.route("/+cspreport/log", methods=["GET", "HEAD", "POST", "PUT", "DELETE", "PATCH"])
def cspreport():
    """
    content security policy report receiver

    Registered for all methods, not just POST, so this exact rule -- not
    the generic show_item catch-all -- is the one Werkzeug matches for
    /+cspreport/log regardless of method. before_wiki()/teardown_wiki()
    skip environment setup for this path unconditionally, so falling
    through to show_item for a non-POST request would crash on missing
    setup (e.g. flaskg.storage) instead of cleanly rejecting the request.
    """
    if request.method != "POST":
        abort(405)

    if request.content_type not in ["application/csp-report"]:
        abort(400, f"Invalid content type '{request.content_type}' for CSP report.")

    if not limit_csp_reports():
        try:
            csp_report = json.loads(request.data.decode("UTF-8"))["csp-report"]
            cspreport_logger.info(f"{request.remote_addr} {request.content_type}: {csp_report}")
        except (json.JSONDecodeError, KeyError, UnicodeDecodeError) as e:
            logger.warning(f"Got CSP report with invalid JSON: {e}")

    return Response("", 204)


def limit_csp_reports() -> bool:
    """
    Checks if the number of CSP reports logged today has reached the configured limit.
    If the configured limit has a negative value, logging is not limited at all.
    """
    cfg = current_app.cfg

    # a negative value means there is no limit
    if (limit_per_day := cfg.content_security_policy_limit_per_day) < 0:
        return False

    if limit_per_day > 0:

        current_app.csp_count += 1
        current_date = datetime.now().strftime("%Y%m%d")

        # reset counter on a new day
        if current_app.csp_last_date != current_date:
            current_app.csp_last_date = current_date
            current_app.csp_count = 1

        # log when reached the limit
        if current_app.csp_count == limit_per_day:
            logger.info("Last CSP report for today, skipping further reports, limit reached.")

        if current_app.csp_count <= limit_per_day:
            return False

    return True


def _compute_item_transclusions(item_name):
    """Compute which items are transcluded into item <item_name>.

    :returns: a set of their item names.
    """
    with flaskg.storage.indexer.ix[LATEST_REVS].searcher() as searcher:
        # The search process should be as fast as possible so use
        # the indexer low-level documents instead of high-level Revisions.
        doc = searcher.document(**{NAME_EXACT: item_name})
        if not doc:
            return set()
        transcluded_names = set(doc[ITEMTRANSCLUSIONS])
        for item_name in transcluded_names.copy():
            transclusions = _compute_item_transclusions(item_name)
            transcluded_names.update(transclusions)
        return transcluded_names


def expand_content_types(filetypes):
    """
    :param filetypes: list of Content Types Selected by user on the More Search Options form
    :Returns: a partial query derived fron user selection of wanted contenttypes.
    """
    all_contenttypes = []
    if filetypes:
        contenttypes = []
        if "markup" in filetypes:
            contenttypes.append(CONTENTTYPE_MARKUP)
        if "text" in filetypes:
            contenttypes.append(CONTENTTYPE_TEXT)
        if "image" in filetypes:
            contenttypes.append(CONTENTTYPE_IMAGE)
        if "audio" in filetypes:
            contenttypes.append(CONTENTTYPE_AUDIO)
        if "video" in filetypes:
            contenttypes.append(CONTENTTYPE_VIDEO)
        if "drawing" in filetypes:
            contenttypes.append(CONTENTTYPE_DRAWING)
        if "other" in filetypes:
            contenttypes.append(CONTENTTYPE_OTHER)
        for ctype in contenttypes:
            for itemtype in ctype:
                all_contenttypes.append(Term("contenttype", itemtype))
        if "unknown" in filetypes:
            known_types = []
            for known in CONTENTTYPES_MAP.keys():
                known_types.append(Term("contenttype", known))
            unknown_types = Not(Or(known_types))
            if not all_contenttypes:
                all_contenttypes.append(unknown_types)
                all_contenttypes = And(all_contenttypes)
                return all_contenttypes
            else:
                all_contenttypes.append(unknown_types)
        all_contenttypes = Or(all_contenttypes)
    return all_contenttypes


def add_facets(facets, time_sorting):
    """
    Adds various facets for the search features.

    :param facets: current facets
    :param time_sorting: defines the sorting order and can have one of the following 3 values :
                     1. default - default search, highest score first
                     2. old - sort old items first
                     3. new - sort new items first
                     4. name - sort by name
    :returns: required facets for the search query
    """
    if time_sorting == "new":
        facets.append(sorting.FieldFacet(MTIME, reverse=True))
    elif time_sorting == "old":
        facets.append(sorting.FieldFacet(MTIME, reverse=False))
    elif time_sorting == "name":
        facets.append(sorting.FieldFacet(NAME_SORT, reverse=False))
    return facets


def parse_scoped_query(query):
    """
    Parses a scoped query starting with '>' into (scope, actual_query).
    For example, '>Lectures design patterns' becomes ('Lectures', 'design patterns').
    If no scope is found, returns (None, query).
    """
    if not query:
        return None, query
    if query.startswith(">"):
        parts = query[1:].split(None, 1)
        if len(parts) == 2:
            return parts[0], parts[1]
        elif len(parts) == 1:
            return parts[0], ""
    return None, query


@frontend.route("/+search", methods=["GET", "POST"])
def search():
    """
    Perform a whoosh search of the index and display the matching items.

    This procedure supports both the one line simple query string and the ajax
    character by character changes to the "More search options" form.
    The default search is across all namespaces in the index and excludes trash.

    The Jinja template formatting the output may also display data related to the
    search such as the whoosh query, hit counts, and score.

    Two prefixes to the query string are supported:
        * A leading backslash causes a browser redirect to the highest scoring search result.
        * A leading > limits the search to an item's subitems.

    namespaces can be entered in 3 different ways:
        * a leading namespace in in a subitem query: >users/joe red
        * explicit reference in the query string: namespace:users
        * clicking a checkbox in the More Search Options form
    The user should choose one way, and avoid conflicting choices.
    """
    search_form = SearchForm.from_flat(request.values)
    ajax = True if request.args.get("boolajax") else False
    valid = search_form.validate()
    time_sorting = False
    filetypes = []
    namespaces = []
    terms = []
    trash = request.args.get("trash", "false")
    leading_ns = ""

    if ajax:
        query = request.args.get("q")
        if not query:
            query = ""
        history = request.args.get("history") == "true"
        time_sorting = request.args.get("time_sorting")
        if time_sorting == "default":
            time_sorting = False
        filetypes = request.args.get("filetypes")
        namespaces = request.args.get("namespaces")
        if filetypes:
            filetypes = filetypes.split(",")[:-1]  # To remove the extra '' at the end of the list
        if namespaces:
            namespaces = namespaces.split(",")[:-1]
            namespaces = ["" if ns == NAMESPACE_UI_DEFAULT else ns for ns in namespaces]
    else:
        query = search_form["q"].value
        if not query:
            query = ""
        history = bool(request.values.get("history"))

    best_match = False

    # we test for query in case this is a test run
    if query and query.startswith("\\"):
        best_match = True
        query = query[1:]

    # if query starts with > extract target item name and query: ">joe red, pink" becomes ("joe", "red pink")
    item_name, query = parse_scoped_query(query)

    # is there a leading namespace in query string
    if item_name:
        in_parts = item_name.split("/", 1)
        if len(in_parts) > 1:
            is_ns = [x[0] for x in current_app.cfg.namespace_mapping if x[0] == in_parts[0]]
            if is_ns:
                if is_ns[0] not in [NAMESPACE_USERPROFILES, NAMESPACE_DEFAULT]:
                    leading_ns = is_ns[0]
                    item_name = in_parts[1]

    if valid or ajax:
        # most fields in the schema use a StandardAnalyzer, it omits fairly frequently used words
        # this finds such words and reports to the user
        analyzer = StandardAnalyzer()
        omitted_words = [token.text for token in analyzer(query) if token.stopped]
        idx_name = ALL_REVS if history else LATEST_REVS
        # NAMENGRAM/SUMMARYNGRAM/CONTENTNGRAM only exist in the LATEST_REVS
        # schema, not ALL_REVS -- including them while searching history
        # raises KeyError deep inside whoosh's query matcher.
        ngram_fields = [NAMENGRAM, SUMMARYNGRAM, CONTENTNGRAM] if idx_name == LATEST_REVS else []
        if best_match:
            qp = flaskg.storage.query_parser([NAMES, *ngram_fields], idx_name=idx_name)
        else:
            qp = flaskg.storage.query_parser([NAMES, TAGS, SUMMARY, CONTENT, COMMENT, *ngram_fields], idx_name=idx_name)
        try:
            q = qp.parse(query)
        except Exception:
            flash(_("""QueryError: invalid search term: {search_term}""").format(search_term=query), "error")
            return render_template("search.html", query=query, medium_search_form=search_form, item_name=item_name)

        if trash == "false":
            q = And([q, Not(Term(TRASH, True))])
        if namespaces:
            ns_terms = [Term(NAMESPACE, ns) for ns in namespaces]
            q = And([q, Or(ns_terms)])
        elif leading_ns:
            ns_terms = [Term(NAMESPACE, leading_ns)]
            q = And([q, Or(ns_terms)])
        all_contenttypes = expand_content_types(filetypes)

        if item_name:
            prefix_name = item_name + "/"
            terms = [Term(NAME_EXACT, item_name), Prefix(NAME_EXACT, prefix_name)]
        if all_contenttypes:
            q = And([q, Or(all_contenttypes)])
        if terms:
            q = And([q, Or(terms)])

        with flaskg.storage.indexer.ix[idx_name].searcher() as searcher:
            # terms is set to retrieve list of terms which matched, in the searchtemplate, for highlight.
            facets = []
            facets = add_facets(facets, time_sorting)
            flaskg.clock.start("search")
            try:
                results = searcher.search(q, limit=100, terms=True, sortedby=facets)
            # this may be an ajax transaction, search.js will handle a full page response
            except QueryError:
                flash(_("""QueryError: invalid search term: {search_term}""").format(search_term=q), "error")
                return render_template("search.html", query=query, medium_search_form=search_form, item_name=item_name)
            # re.error, not re.PatternError: the latter is only available on Python 3.13+
            # (a more clearly-named alias for re.error), and moin supports 3.11 and 3.12
            # too, where referencing it here would itself raise an unhandled AttributeError.
            except re.error:
                flash(_("""QueryError: invalid regex in search term: {search_term}""").format(search_term=q), "error")
                return render_template("search.html", query=query, medium_search_form=search_form, item_name=item_name)
            except TermNotFound:
                flash(_("""TermNotFound: field is not indexed: {search_term}""").format(search_term=q), "error")
                return render_template("search.html", query=query, medium_search_form=search_form, item_name=item_name)

            flaskg.clock.stop("search")

            if best_match and results:
                return redirect(url_for_item(results[0][NAMES]))

            flaskg.clock.start("search render")
            if ajax:
                html = render_template(
                    "ajaxsearch.html",
                    results=results,
                    query=query,
                    omitted_words=", ".join(omitted_words),
                    history=history,
                    whoosh_query=q,
                    flaskg=flaskg,
                    subitem_target=item_name,
                    idx_name=idx_name,
                )
            else:
                html = render_template(
                    "search.html",
                    results=results,
                    query=query,
                    omitted_words=", ".join(omitted_words),
                    history=history,
                    whoosh_query=q,
                    flaskg=flaskg,
                    subitem_target=item_name,
                    medium_search_form=search_form,
                    idx_name=idx_name,
                )
            flaskg.clock.stop("search render")
    else:
        html = render_template("search.html", query=query, medium_search_form=search_form, subitem_target=item_name)
    return html


def add_presenter(wrapped, view, add_trail=False, abort404=True):
    """
    Add new "presenter" views.

    Presenter views handle GET requests to locations like
    +{view}/+<rev>/<item_name> and +{view}/<item_name>, and always try to
    look up the item before processing.

    :param view: name of view
    :param add_trail: whether to call flaskg.user.add_trail
    :param abort404: whether to abort(404) for nonexistent items
    """

    @frontend.route(f"/+{view}/+<rev>/<itemname:item_name>")
    @frontend.route(f"/+{view}/<itemname:item_name>", defaults=dict(rev=CURRENT))
    @wraps(wrapped)
    def wrapper(item_name, rev):
        try:
            item = Item.create(item_name, rev_id=rev)
        except AccessDenied:
            abort(403)
        if abort404 and isinstance(item, NonExistent):
            abort(404, item_name)
        if add_trail:
            flaskg.user.add_trail(item_name, aliases=item.meta.revision.fqnames)
        """if view has been called with default rev=CURRENT we can avoid an index query in flash_if_item_deleted"""
        item.is_current = rev == CURRENT
        return wrapped(item)

    return wrapper


def presenter(view, add_trail=False, abort404=True):
    """
    Decorator factory to apply add_presenter().
    """
    return partial(add_presenter, view=view, add_trail=add_trail, abort404=abort404)


def flash_if_item_deleted(item_name, rev_id, itemrev):
    """
    Show flash info message if target item is deleted, show another message if revision is deleted.
    Return True if item is deleted or this revision is deleted.
    """
    rev_id = CURRENT if getattr(itemrev, "is_current", False) else rev_id
    if not rev_id == CURRENT:
        ret = False
        current_item = Item.create(item_name, rev_id=CURRENT)
        if TRASH in current_item.meta and current_item.meta[TRASH]:
            flash(_("This item is deleted."), "info")
            ret = True
        if TRASH in itemrev.meta and itemrev.meta[TRASH]:
            flash(_("This item revision is deleted."), "info")
            ret = True
        return ret
    elif TRASH in itemrev.meta and itemrev.meta[TRASH]:
        flash(_("This item is deleted."), "info")
        return True
    return False


def get_item_permissions(fqname, item):
    """
    get users permissions for item
    Return a dict with permission type and permission
    """
    permission_list = ["write", "create", "destroy"]
    user = flaskg.user.may.names
    item_may = dict([(key, flaskg.storage.may(fqname, key, usernames=user, item=item)) for key in permission_list])
    return item_may


# The first form accepts POST to allow modifying behavior like modify_item.
# The second form only accepts GET since modifying a historical revision is not allowed.
@frontend.route("/<itemname:item_name>", defaults=dict(rev=CURRENT), methods=["GET", "POST"])
@frontend.route("/+show/+<rev>/<itemname:item_name>", methods=["GET"])
def show_item(item_name: str, rev: str) -> ResponseBase | str:
    fqname = split_fqname(item_name)
    item_displayed.send(current_app._get_current_object(), fqname=fqname)
    if not fqname.value and fqname.field == NAME_EXACT:
        fqname = fqname.get_root_fqname()
        return redirect(url_for_item(fqname))
    try:
        with Item.create(item_name, rev_id=rev) as item:
            if item.itemtype != ITEMTYPE_NONEXISTENT:
                flaskg.user.add_trail(item_name, aliases=item.meta.revision.fqnames)
            item_is_deleted = flash_if_item_deleted(item_name, rev, item)
            item_may = get_item_permissions(fqname, item)
            result = item.do_show(rev, item_is_deleted=item_is_deleted, item_may=item_may)
    except AccessDenied:
        abort(403)
    except FieldNotUniqueError:
        revisions = flaskg.storage.documents(**fqname.query)
        fq_names: list[CompositeName] = []
        for revision in revisions:
            fq_names.extend(revision.fqnames)
        return render_template(
            "link_list_no_item_panel.html",
            headline=_("Items with {field} {value}").format(field=fqname.field, value=fqname.value),
            fqname=fqname,
            fq_names=fq_names,
        )
    return result


@frontend.route("/<itemname:item_name>/")  # note: unwanted trailing slash
@frontend.route("/+show/<itemname:item_name>")
def redirect_show_item(item_name):
    return redirect(url_for_item(item_name))


@presenter("dom", abort404=False)
def show_dom(item):
    if isinstance(item, NonExistent):
        status = 404
    else:
        status = 200
    content = render_template("dom.xml", data_xml=safe_markup(item.content.render_data_xml()))
    return Response(content, status, mimetype="text/xml")


# XXX this is just a temporary view to test the indexing converter
@frontend.route("/+indexable/+<rev>/<itemname:item_name>")
@frontend.route("/+indexable/<itemname:item_name>", defaults=dict(rev=CURRENT))
def indexable(item_name, rev):
    from moin.storage.middleware.indexing import convert_to_indexable

    try:
        item = flaskg.storage[item_name]
        rev = item[rev]
    except KeyError:
        abort(404, item_name)
    content = convert_to_indexable(rev.meta, rev.data, item_name)
    return Response(content, 200, mimetype="text/plain")


@presenter("highlight")
def highlight_item(item):
    with item:
        rev_navigation_ids_dates = rev_navigation.prior_next_revs(request.view_args["rev"], item.meta[ITEMID])
        item_is_deleted = flash_if_item_deleted(item.fqname.fullname, item.rev.meta[REVID], item)
        item_may = get_item_permissions(item.fqname, item)
        try:
            ret = render_template(
                "highlight.html",
                item=item,
                item_name=item.name,
                fqname=item.fqname,
                data_text=safe_markup(item.content.render_data_highlight()),
                rev=item.rev,
                rev_navigation_ids_dates=rev_navigation_ids_dates,
                meta=item._meta_info(),
                item_is_deleted=item_is_deleted,
                may=item_may,
            )
        except UnicodeDecodeError:
            return _crash(item, None, None)
        return ret


@presenter("meta", add_trail=True)
def show_item_meta(item):
    with item:
        rev_navigation_ids_dates = rev_navigation.prior_next_revs(request.view_args["rev"], item.meta[ITEMID])
        item_is_deleted = flash_if_item_deleted(item.fqname.fullname, item.rev.meta[REVID], item)
        item_may = get_item_permissions(item.fqname, item)
        ret = render_template(
            "meta.html",
            item=item,
            item_name=item.name,
            fqname=item.fqname,
            rev=item.rev,
            contenttype=item.contenttype,
            rev_navigation_ids_dates=rev_navigation_ids_dates,
            meta=item._meta_info(),
            item_is_deleted=item_is_deleted,
            may=item_may,
        )
        return ret


@frontend.route("/+content/+<rev>/<itemname:item_name>")
@frontend.route("/+content/<itemname:item_name>", defaults=dict(rev=CURRENT))
def content_item(item_name: str, rev: str):
    """same as show_item, but we only show the content"""
    fqname = split_fqname(item_name)
    item_displayed.send(current_app, fqname=fqname)
    try:
        item = Item.create(item_name, rev_id=rev)
    except AccessDenied:
        abort(403)
    if isinstance(item, NonExistent):
        abort(404, item_name)
    return render_template("content.html", item_name=item.name, data_rendered=safe_markup(item.content.render_data()))


@frontend.route("/+slideshow/<itemname:item_name>", defaults=dict(rev=CURRENT))
def slide_item(item_name, rev):
    """same as show_item, but we only show the content"""
    fqname = split_fqname(item_name)
    item_displayed.send(current_app, fqname=fqname)
    try:
        item = Item.create(item_name, rev_id=rev)
    except AccessDenied:
        abort(403)
    if isinstance(item, NonExistent):
        abort(404, item_name)
    data_rendered = safe_markup(item.content.render_data_slide())
    return render_template("slideshow.html", item_name=item.name, fqname=item.fqname, data_rendered=data_rendered)


@presenter("get")
def get_item(item):
    return item.content.do_get()


@presenter("download")
def download_item(item):
    mimetype = request.values.get("mimetype")
    return item.content.do_get(force_attachment=True, mimetype=mimetype)


class ConvertForm(Form):
    new_type = Select.using(label=L_("New Content Type")).out_of(
        (
            ("text/x.moin.wiki;charset=utf-8", "MoinWiki"),
            ("text/x-markdown;charset=utf-8", "Markdown"),
            ("text/x-rst;charset=utf-8", "ReST"),
            ("application/x-xhtml-moin-page", "HTML"),
            ("application/docbook+xml;charset=utf-8", "DocBook"),
        )
    )
    comment = OptionalText.using(label=L_("Comment")).with_properties(placeholder=L_("Comment about your change"))
    submit_label = L_("OK")


@frontend.route("/+convert/<itemname:item_name>", methods=["GET", "POST"])
def convert_item(item_name):
    """
    Convert an item to a new or same content type.

    Converting an item to the same content type and then showing a diff
    is useful for hand-checking round trip conversions.

    The input may be any text-like item, the output is limited to
    the available converters.
    """
    try:
        item = Item.create(item_name, rev_id=CURRENT)
    except AccessDenied:
        abort(403)
    if isinstance(item, NonExistent):
        abort(404, item_name)
    item_may = get_item_permissions(item_name, item)
    form = ConvertForm.from_flat(request.form)
    if request.method in ["GET", "HEAD"]:
        return render_template(
            "convert.html",
            item=item,
            form=form,
            contenttype=item.contenttype,
            fqname=split_fqname(item_name),
            may=item_may,
        )

    item.rev.data.seek(0)
    content = item.rev.data.read()
    input_conv = reg.get(Type(item.contenttype), type_moin_document)
    dom = input_conv(content, item.contenttype)

    try:
        if not item.contenttype == form["new_type"].value:
            if not (
                item.contenttype in CONTENTTYPE_NO_EXPANSION and form["new_type"].value in CONTENTTYPE_NO_EXPANSION
            ):
                # expand DOM only when converting to dissimilar item types (moin and creole are similar)
                dom = item.content._expand_document(dom, RenderContext())

        conv_out = reg.get(type_moin_document, Type(form["new_type"].value), context=RenderContext())
        out = conv_out(dom)
    except Exception:
        logger.exception("Error converting item: %s", item.fqname)
        flash(L_("Item conversion failed"), "error")
        return redirect(url_for_item(**item.fqname.split))
    meta = dict(item.meta)
    if form["new_type"].value == "application/x-xhtml-moin-page":
        # serialize the html tree created by the html converter, and change content type
        out = conv_serialize(out, {html.namespace: ""})
        meta[CONTENTTYPE] = "text/html;charset=utf-8"
    elif form["new_type"].value == "application/docbook+xml;charset=utf-8":
        namespaces = {docbook.namespace: "", xlink.namespace: "xlink", xml.namespace: "xml"}
        out = conv_serialize(out, namespaces, "xml")
        meta[CONTENTTYPE] = form["new_type"].value
    else:
        meta[CONTENTTYPE] = form["new_type"].value
    out = out.encode(CHARSET)
    size, hash_name, hash_digest = hash_hexdigest(out)
    out = BytesIO(out)
    meta[hash_name] = hash_digest
    meta[SIZE] = size
    meta[PARENTID] = meta[REVID]
    meta[REVID] = make_uuid()
    meta[MTIME] = int(time.time())
    meta[REV_NUMBER] = meta.get(REV_NUMBER, 0) + 1
    meta[COMMENT] = form["comment"].value
    del meta[DATAID]
    out.seek(0)
    backend = flaskg.storage
    storage_item = backend.get_item(**item.fqname.query)
    newrev = storage_item.store_revision(
        meta,
        out,
        overwrite=False,
        action=str(ACTION_CONVERT),
        contenttype_current=Type(form["new_type"].value),
        contenttype_guessed=Type(form["new_type"].value),
        return_rev=True,
    )
    item_modified.send(
        current_app,
        fqname=meta[NAME][0],
        action=ACTION_CONVERT,
        data=BytesIO(content),
        meta=item.meta,
        new_data=out,
        new_meta=newrev.meta,
    )
    flash(L_("Item converted successfully"), "info")
    return redirect(url_for_item(**item.fqname.split))


@frontend.route("/+modify/<itemname:item_name>", methods=["GET", "POST"])
def modify_item(item_name):
    """Modify the wiki item item_name.

    On GET, displays a form.
    On POST, saves the new page (unless there's an error in input).
    After successful POST, redirects to the page.
    """
    # XXX drawing applets don't send itemtype
    itemtype = request.values.get("itemtype", ITEMTYPE_DEFAULT)
    contenttype = request.values.get("contenttype")
    try:
        item = Item.create(item_name, itemtype=itemtype, contenttype=contenttype)
    except AccessDenied:
        abort(403)
    if not flaskg.user.may.write(item_name):
        abort(403)
    with item:
        item_may = get_item_permissions(item_name, item)
        try:
            ret = item.do_modify(item_may=item_may)
        except ValueError as err:
            # user may have changed or deleted namespace, contenttype... causing meta data validation failure
            # or data unicode validation failed
            flash(str(err), "error")
            return redirect(url_for_item(item_name))
        return ret


class TargetChangeForm(BaseChangeForm):
    target = RequiredText.using(label=L_("Target")).with_properties(
        placeholder=L_("The name of the target item"), autofocus=True
    )


class ValidRevert(Validator):
    """
    Validator for a valid revert form.
    """

    invalid_name_msg = ""

    def validate(self, element, state):
        """
        Check whether the names present in the previous meta are not taken by some other item.
        """
        try:
            validate_name(state["meta"], state["meta"].get(ITEMID))
            return True
        except NameNotValidError as e:
            self.invalid_name_msg = _(str(e))
            return self.note_error(element, state, "invalid_name_msg")


class RevertItemForm(BaseChangeForm):
    name = "revert_item"
    validators = [ValidRevert()]


class DeleteItemForm(BaseChangeForm):
    name = "delete_item"
    delete_subitems = Checkbox.using(label=L_("Delete all subitems listed below if checked:"))


class DestroyItemForm(BaseChangeForm):
    name = "destroy_item"
    destroy_subitems = Checkbox.using(label=L_("Destroy all subitems listed below if checked:"))


class RenameItemForm(TargetChangeForm):
    """
    Validator for a rename form.
    """

    def validate(self, element, state):
        """
        Element is a dict containing keys for 'name' and 'namespace'.
        state is current itemid.
        """
        try:
            validate_name(element, state)
            return True
        except NameNotValidError:
            return False


@frontend.route("/+create", methods=["POST"])
def create_item():
    """
    A user has corrected an invalid item name keyed into the +index > Create dialog or browser's URL.
    """
    form = CreateItemForm.from_flat(request.form)
    item_name = form["target"]
    return redirect(url_for_item(item_name))


@frontend.route("/+revert/+<rev>/<itemname:item_name>", methods=["GET", "POST"])
def revert_item(item_name, rev):
    try:
        item = Item.create(item_name, rev_id=rev)
    except AccessDenied:
        abort(403)
    if not flaskg.user.may.write(item_name):
        abort(403)
    if isinstance(item, NonExistent):
        abort(404, item_name)
    with item:
        if request.method in ["GET", "HEAD"]:
            form = RevertItemForm.from_defaults()
        elif request.method == "POST":
            form = RevertItemForm.from_flat(request.form)
            state = dict(fqname=item.fqname, meta=dict(item.meta))
            if form.validate(state):
                item.revert(form["comment"])
                name = CompositeName(item.fqname.namespace, NAME_EXACT, item.name)
                return redirect(url_for_item(name))
        ret = render_template(
            "revert.html",
            item=item,
            fqname=item.fqname,
            rev_id=rev,
            form=form,
            data_rendered=safe_markup(item.content.render_data()),
        )
        return ret


@frontend.route("/+rename/<itemname:item_name>", methods=["GET", "POST"])
def rename_item(item_name):
    try:
        item = Item.create(item_name)
    except AccessDenied:
        abort(403)
    if not flaskg.user.may.write(item.fqname):
        abort(403)
    if isinstance(item, NonExistent):
        abort(404, item_name)
    with item:
        item_may = get_item_permissions(item_name, item)
        subitem_names = []
        if request.method in ["GET", "HEAD"]:
            form = RenameItemForm.from_defaults()
            form["target"] = ", ".join(item.names)
            subitems = item.get_subitem_revs()
            item_names = tuple(x + "/" for x in item.names)
            subitem_names = [y for x in subitems for y in x.meta[NAME] if y.startswith(item_names)]
        elif request.method == "POST":
            form = RenameItemForm.from_flat(request.form)
            target = form["target"]
            targets = [x.strip() for x in str(target).split(",") if x]
            alt_meta = {}
            alt_meta[NAME] = targets
            alt_meta[NAMESPACE] = item.meta[NAMESPACE]

            if form.validate(alt_meta, item.meta[ITEMID]):
                comment = form["comment"].value
                try:
                    fqname = CompositeName(item.fqname.namespace, item.fqname.field, targets[0])
                    item.rename(targets, comment)
                    # the item was successfully renamed, show it with new name or first name if list
                    return redirect(url_for_item(fqname))
                except NameNotUniqueError as e:
                    flash(str(e), "error")
                except MissingParentError as e:
                    flash(str(e), "error")
        ret = render_template(
            "rename.html",
            item=item,
            item_name=item_name,
            item_names=item.names,
            subitem_names=subitem_names,
            fqname=item.fqname,
            form=form,
            data_rendered=safe_markup(item.content.render_data()),
            len=len,
            may=item_may,
        )
        return ret


@frontend.route("/+delete/<itemname:item_name>", methods=["GET", "POST"])
def delete_item(item_name):
    try:
        item = Item.create(item_name)
    except AccessDenied:
        abort(403)
    if not flaskg.user.may.write(item.fqname):
        abort(403)
    if isinstance(item, NonExistent):
        abort(404, item_name)
    with item:
        item_may = get_item_permissions(item_name, item)
        subitem_names = []
        if request.method in ["GET", "HEAD"]:
            form = DeleteItemForm.from_defaults()
            subitems = list(item.get_subitem_revs())
            item_names = tuple(x + "/" for x in item.names)
            subitem_names = [y for x in subitems for y in x.meta[NAME] if y.startswith(item_names)]

            data_rendered = safe_markup(item.content.render_data())
            alias_names = set(item.names) - {item_name}
        elif request.method == "POST":
            form = DeleteItemForm.from_flat(request.form)
            if form.validate():
                comment = form["comment"].value
                do_subitems = form["delete_subitems"].value
                try:
                    item.delete(comment, do_subitems=do_subitems)
                except AccessDenied:
                    abort(403)
                return redirect(url_for_item(item_name))
        ret = render_template(
            "delete.html",
            item=item,
            item_name=item_name,
            alias_names=tuple(alias_names),
            subitem_names=subitem_names,
            fqname=split_fqname(item_name),
            form=form,
            data_rendered=data_rendered,
            may=item_may,
        )
        return ret


def _delete_items(itemnames: list[str], comment: str, do_subitems: bool, do_destroy: bool) -> ItemDeletionResult:

    result = ItemDeletionResult()

    for itemname_url in itemnames:
        itemname = urllib.parse.unquote(itemname_url)  # itemname is url quoted str
        try:
            with Item.create(itemname) as item:
                if isinstance(item, NonExistent):
                    # we should not try to destroy a nonexistent item,
                    # user probably checked a subitem and checked do subitems
                    message = _("Item '{bad_name}' does not exist or you do not have permission to access it.").format(
                        bad_name=item.name
                    )
                    result.messages.append(message)
                    continue

                if do_destroy:
                    subitem_names: list[str] = []
                    if do_subitems:
                        subitems = item.get_subitem_revs()
                        # if subitem has alias of unselected sibling or ancester, it will be included
                        subitem_names += chain.from_iterable([x.meta.revision.names for x in subitems])
                    result += item.destroy(comment=comment, destroy_item=True, subitem_names=subitem_names)
                    log_destroy_action(item, subitem_names, comment)
                    result.itemnames += subitem_names
                else:
                    try:
                        result += item.delete(comment, do_subitems=do_subitems)
                    except AccessDenied:
                        # some deletes may have succeeded, one failed, there may be unprocessed items
                        msg = _("Access denied for a subitem of {bad_name}, check History for status.").format(
                            bad_name=itemname
                        )
                        result.messages.append(msg)
                result.itemnames += itemnames
        except AccessDenied:
            result.messages.append(_("Access denied processing '{bad_name}'.").format(bad_name=itemname))

    return result


def _ajax_delete_request() -> tuple[list[str], str, bool]:
    """Validate and extract the common JSON fields for ajaxdelete/ajaxdestroy.

    Raises 400 when the request is not a JSON object, or when the
    itemnames/comment fields are missing or have the wrong shape,
    instead of letting an assert, a bare dict lookup, or a non-string
    itemname turn into an unhandled 500 downstream.
    """
    if not request.is_json:
        abort(400, "Expected a JSON request body")
    data = request.json
    if not isinstance(data, dict):
        abort(400, "Expected a JSON object")
    itemnames = data.get("itemnames")
    comment = data.get("comment")
    if not isinstance(itemnames, list) or not isinstance(comment, str):
        abort(400, "Missing itemnames or comment")
    if not all(isinstance(itemname, str) for itemname in itemnames):
        abort(400, "Non-string itemname")
    do_subitems = data.get("do_subitems", False)
    return itemnames, comment, do_subitems


@frontend.route("/+ajaxdelete", defaults=dict(item_name=""), methods=["POST"])
@frontend.route("/+ajaxdelete/<itemname:item_name>", methods=["POST"])
def ajaxdelete(item_name: str) -> Response:
    """
    Handles an ajax delete request.

    Incoming item_name not currently used, contains parent name of items to be deleted/destroyed or ''.

    JSON response object includes these lists:
        - itemnames: list of item names and subnames successfully deleted/destroyed in url format
        - messages: formatted success/fail message for each item processed
    """
    itemnames, comment, do_subitems = _ajax_delete_request()
    result = _delete_items(itemnames, comment, do_subitems, do_destroy=False)
    return jsonify(result.as_dict())


@frontend.route("/+ajaxdestroy", defaults=dict(item_name=""), methods=["POST"])
@frontend.route("/+ajaxdestroy/<itemname:item_name>", methods=["POST"])
def ajaxdestroy(item_name: str) -> Response:
    """
    Handles an ajax destroy request.

    Incoming item_name not currently used, contains parent name of items to be deleted/destroyed or ''.

    JSON response object includes these lists:
        - itemnames: list of item names and subnames successfully deleted/destroyed in url format
        - messages: formatted success/fail message for each item processed
    """
    itemnames, comment, do_subitems = _ajax_delete_request()
    result = _delete_items(itemnames, comment, do_subitems, do_destroy=True)
    return jsonify(result.as_dict())


def _create_item_from_file_upload(item_name, data_file):
    message = ""
    base_file_name = os.path.basename(data_file.filename)
    file_name = secure_filename(base_file_name)
    if file_name != base_file_name:
        message = _("File Successfully uploaded and renamed from {bad_name} to {good_name}. ").format(
            bad_name=base_file_name, good_name=file_name
        )
    subitem_name = file_name
    item_name = f"{item_name}/{subitem_name}" if item_name else subitem_name
    mt = MimeType.from_filename(file_name)
    contenttype = mt.content_type(charset="utf-8")
    small_meta = {CONTENTTYPE: contenttype}

    details = dict(file=item_name, name=subitem_name, message=message, contenttype=contenttype_to_class(contenttype))

    valid = validate_data(small_meta, data_file.stream)
    if not valid:
        message = _(
            "UnicodeDecodeError, upload failed, not a text file, nothing saved: '{file_name}'. "
            "Try changing the name."
        ).format(file_name=file_name)
        details["message"] = message
        return None, details

    with jfu_server_lock:
        try:
            item = Item.create(item_name)
            if not isinstance(item, NonExistent):
                message += _("File Successfully uploaded, existing file overwritten: '{file_name}'.").format(
                    file_name=file_name
                )
            revid, size = item.modify({"itemtype": ITEMTYPE_DEFAULT}, data_file.stream, contenttype_guessed=contenttype)
        except AccessDenied:
            # return 200 status with error message
            message = _("Permission denied, upload failed: '{file_name}'.").format(file_name=file_name)
            details["message"] = message
            return None, details

    item_modified.send(current_app, fqname=item.fqname, action=ACTION_SAVE, new_meta=item.meta)

    message = _("File Successfully uploaded: '{item_name}'.").format(item_name=item_name)
    details["message"] = message
    details["revid"] = revid
    details["size"] = str(size)

    return item, details


@frontend.route("/+ajaxmodify", methods=["POST"], defaults=dict(item_name=""))
@frontend.route("/+ajaxmodify/<path:item_name>", methods=["POST"])
def ajaxmodify(item_name):
    new_name = request.values.get("new_name")
    if not new_name:
        abort(404, new_name)
    if item_name:
        new_name = f"{item_name}/{new_name}"
    return redirect(url_for_item(new_name))


def _get_subitems(item_names: list[str], action_auth: str):

    all_alias_names: set[str] = set()
    all_subitem_names: set[str] = set()
    all_selected_names: set[str] = set()
    all_rejected_names: set[str] = set()

    for item_name in item_names:
        item_name = urllib.parse.unquote(item_name)
        try:
            item = Item.create(item_name, rev_id=CURRENT)
        except AccessDenied:
            abort(403)  # should never happen

        if isinstance(item, NonExistent):
            # user deletes item with alias, then tries to delete same item with other alias
            all_rejected_names.add(item_name)
            continue

        fqname = item.fqname
        if action_auth == "destroy":
            if not flaskg.user.may.destroy(fqname):
                # user can read this item, but not destroy
                all_rejected_names.add(item_name)
                continue
        else:
            if not flaskg.user.may.write(fqname):
                # user can read this item, but not delete
                all_rejected_names.add(item_name)
                continue

        alias_names = []
        subitems = list(item.get_subitem_revs())

        # TODO: add check for delete/destroy auth, add to rejected names,
        # subitems may have alias names pointing to sibling or parent of user selected items

        if fqname.namespace:
            namespace_prefix = f"{fqname.namespace}/"  # used to build fullname for aliases and subitems
        else:
            namespace_prefix = ""

        subitem_names = [f"{namespace_prefix}{y}" for x in subitems for y in x.meta[NAME]]

        if not [item.name] == item.names:
            alias_names = [f"{namespace_prefix}{x}" for x in item.names if not x == item.name]

        all_alias_names.update(alias_names)
        all_subitem_names.update(subitem_names)
        all_selected_names.add(item_name)

    return {
        "subitem_names": sorted(list(all_subitem_names)),
        "alias_names": list(all_alias_names),
        "selected_names": list(all_selected_names),
        "rejected_names": list(all_rejected_names),
    }


@frontend.route("/+ajaxsubitems", methods=["POST"])
def ajaxsubitems():
    """
    Given a list of item names, return lists of alias names, subitem names,
    selected names (where user has auth to delete or destroy),
    and rejected names (where user has auth to read, but not delete or destroy).

    Note subitems are not checked for destroy auth.
    """
    item_names = request.values.getlist("item_names[]")
    action_auth = request.values.get("action_auth")
    result = _get_subitems(item_names, action_auth)
    return jsonify(result)


def log_destroy_action(item, subitem_names, comment, revision=None):
    """
    Document the destruction of an item or item revision.
    """
    destroy_info = [
        ("An item has been destroyed", ""),
        ("  Names", item.meta[NAME]),
        ("  Old Name", item.meta[NAME_OLD]),
        ("  Subitem Names", subitem_names),
        ("  Namespace", item.meta[NAMESPACE]),
        ("  Last Modified Time", format_datetime(utcfromtimestamp(item.meta[MTIME]))),
        ("  Last Modified By", item.meta[ADDRESS]),
        ("  Destroyed Time", format_datetime(utcfromtimestamp(time.time()))),
        ("  Destroyed By", flaskg.user.name),
        ("  Content Type", item.meta[CONTENTTYPE]),
        ("  Revision Number", item.meta[REV_NUMBER]),
        ("  Item Size", item.meta[SIZE]),
        ("  Comment", comment),
    ]
    if revision:
        destroy_info[0] = ("An item revision has been destroyed", item.meta[REV_NUMBER])
    elif subitem_names:
        destroy_info[0] = ("An item and all item subitems have been destroyed", "")
    for name, val in destroy_info:
        logger.info(f"{name}: {val}")


@frontend.route("/+destroy/+<rev>/<itemname:item_name>", methods=["GET", "POST"])
@frontend.route("/+destroy/<itemname:item_name>", methods=["GET", "POST"], defaults=dict(rev=None))
def destroy_item(item_name, rev):
    """
    If incoming item_name has alias names, then destroy processing is different than delete
    processing. With delete, the alias names survive intact. With destroy, the underlying data
    and meta files are removed so all alias names are destroyed.

    If the incoming target item `a` is deleted (Trash=True), then it is expected that all subitems
    of `a` are also deleted. Any subitems of `a` that are found using the metadata NAME_OLD
    links will be destroyed.

    If an item `a` with an alias `b` is deleted, then it is not possible to destroy `a` because
    `a` is not in the admin Trash list and there is no means of selecting `a`. However, any subitems
    of `a` that were deleted will appear in the admin Trash list and may be destroyed individually.

    :param item_name: item name or item ID if item is deleted
    :param rev: None if all revisions are to be destroyed or revision ID for specific revision
    :return: if GET rendered template, else POST will redirect to url to create item
    """
    if rev is None:
        # no revision given
        _rev = CURRENT  # for item creation
        destroy_item = True
    else:
        _rev = rev
        destroy_item = False

    try:
        item = Item.create(item_name, rev_id=_rev)
    except AccessDenied:
        abort(403)

    fqname = item.fqname
    if not flaskg.user.may.destroy(fqname):
        abort(403)

    if isinstance(item, NonExistent):
        abort(404, fqname.fullname)

    with item:
        item_may = get_item_permissions(fqname, item)
        item_is_deleted = flash_if_item_deleted(item_name, rev, item)

        subitem_names = []
        alias_names = []
        if rev is None and item_is_deleted:
            item_name = item.meta[NAME_OLD][0]
            subitems = item.get_subitem_revs()
            subitem_names = [y for x in subitems for y in x.meta[NAME_OLD] if y.startswith(item_name + "/")]
            if not [item_name] == item.meta[NAME_OLD]:
                alias_names = [x for x in item.meta[NAME_OLD] if not x == item_name]
        elif rev is None:
            subitems = item.get_subitem_revs()
            subitem_names = [y for x in subitems for y in x.meta[NAME] if y.startswith(item_name + "/")]
            if not [item.name] == item.names:
                alias_names = [x for x in item.names if not x == item.name]

        if request.method in ["GET", "HEAD"]:
            form = DestroyItemForm.from_defaults()
        elif request.method == "POST":
            form = DestroyItemForm.from_flat(request.form)
            if form.validate():
                comment = form["comment"].value
                do_subitems = form["destroy_subitems"].value
                if not do_subitems:
                    subitem_names = []
                try:
                    result = item.destroy(comment=comment, destroy_item=destroy_item, subitem_names=subitem_names)
                    for message in result.messages:
                        flash(message, "info")
                except AccessDenied:
                    abort(403)
                log_destroy_action(item, subitem_names, comment, revision=rev)
                # show user item is deleted by showing "item does not exist, create it?" page
                return redirect(url_for_item(item_name))

        response = render_template(
            "destroy.html",
            item=item,
            item_name=item_name if item.meta[NAME] else item.meta[NAME_OLD][0],
            subitem_names=subitem_names,
            alias_names=alias_names,
            fqname=fqname,
            rev_id=rev,
            form=form,
            data_rendered=safe_markup(item.content.render_data()),
            item_is_deleted=item_is_deleted,
            may=item_may,
        )

        return response


def _upload_file(item_name: str) -> tuple[Item | None, dict[str, str]]:

    file_storage = request.files.get("file_storage")

    try:
        item, details = _create_item_from_file_upload(item_name, file_storage)
    except Exception as err:
        item = None
        details = {"message": str(err)}
    finally:
        if file_storage is not None:
            file_storage.close()

    return item, details


@frontend.route("/+jfu-server/<itemname:item_name>", methods=["POST"])
@frontend.route("/+jfu-server", defaults=dict(item_name=""), methods=["POST"])
def jfu_server(item_name):
    """
    jquery-file-upload server component, returns a json response
    """
    item, details = _upload_file(item_name)
    if item is None:
        details.update(css_class="jfu-failed")
    else:
        details.update(url=url_for(".show_item", item_name=item.fqname))
    return make_response(jsonify(**details), 200)


def contenttype_selects_gen():
    for g in content_registry.group_names:
        description = ", ".join([e.display_name for e in content_registry.groups[g]])
        yield g, L_(g), description
    yield "Unknown Items", None, "Items of contenttype unknown to MoinMoin"


ContenttypeGroup = MultiSelect.of(Enum.out_of(contenttype_selects_gen())).using(optional=True)


class IndexForm(Form):
    contenttype = ContenttypeGroup
    show_create_item = Boolean.with_properties(widget=WIDGET_HIDDEN).using(default=False)
    show_namespace_list = Boolean.with_properties(widget=WIDGET_HIDDEN).using(default=False)
    show_content_filter = Boolean.with_properties(widget=WIDGET_HIDDEN).using(default=False)
    submit_label = L_("Apply Filter")


@frontend.route("/+index", defaults=dict(item_name=""), methods=["GET", "POST"])
@frontend.route("/+index/<path:item_name>", methods=["GET", "POST"])
def index(item_name: str):
    """
    Generate data for various index reports: global, sub-item, starts with character,
    or namespace. Identify missing items causing orphan sub-items.
    """

    form = IndexForm.from_flat(list(request.args.items(multi=True)) + list(request.form.items(multi=True)))

    action = request.args.get("action")

    selected_names = []
    alias_names = []
    rejected_names = []
    subitem_names = []

    def _safe_referrer_target() -> str:
        # Referer is user-controlled; only honour it when it points
        # back into this wiki. Fall back to the current index view.
        ref = request.referrer
        if not ref:
            return url_for(".index", item_name=item_name)
        target = urllib.parse.urlparse(ref)._replace(query="").geturl()
        if isinstance(target, bytes):
            try:
                target = target.decode("utf-8")
            except UnicodeDecodeError:
                return url_for(".index", item_name=item_name)
        if not target.startswith(request.host_url) or "/+" in target:
            return url_for(".index", item_name=item_name)
        return target

    if request.method == "POST":

        if action == "cancel" or action == "close":
            return redirect(_safe_referrer_target())

        elif action == "download-file":
            item_names = request.form.getlist("itemname")
            if len(item_names) == 1:
                fqname = split_fqname(item_names[0])
                item = Item.create(item_names[0], rev_id=CURRENT)
                if item is not None and item.itemtype != ITEMTYPE_NONEXISTENT:
                    return item.content.do_get(force_attachment=True)
                else:
                    flash("Item not found.", "info")
            else:
                flash("Only a single file can be downloaded", "info")

            return redirect(_safe_referrer_target())

        elif action == "upload-file":
            uploaded_item, details = _upload_file(item_name)
            flash(details.get("message", "Upload finished"), "info")
            return redirect(_safe_referrer_target())

        elif action == "delete" or action == "destroy":
            item_names = request.form.getlist("itemname")
            result = _get_subitems(item_names, action)
            selected_names = result["selected_names"]
            alias_names = result["alias_names"]
            rejected_names = result["rejected_names"]
            subitem_names = result["subitem_names"]

        elif action == "submit-deletion":
            try:
                item_names = literal_eval(request.form.get("selected-names") or "")
            except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
                abort(400, "Invalid selected-names")
            if not isinstance(item_names, list) or not all(isinstance(name, str) for name in item_names):
                abort(400, "Invalid selected-names")
            comment = request.form.get("comment")
            do_subitems = request.form.get("do_subitems", type=bool)
            do_destroy = request.form.get("delete-action") == "destroy"
            result = _delete_items(item_names, comment, do_subitems, do_destroy)
            for message in result.messages:
                flash(message, "info")
            return redirect(_safe_referrer_target())

        elif action == "create-new-item":
            new_name = request.values.get("new_name")
            if not new_name:
                abort(404, new_name)
            if item_name:
                new_name = f"{item_name}/{new_name}"
            return redirect(url_for_item(new_name))

        elif action == "toggle-create-item":
            form["show_create_item"] = not form["show_create_item"]
            form["show_namespace_list"] = False
            form["show_content_filter"] = False

        elif action == "toggle-namespace-display":
            form["show_create_item"] = False
            form["show_namespace_list"] = not form["show_namespace_list"]
            form["show_content_filter"] = False

        elif action == "toggle-content-filter":
            form["show_create_item"] = False
            form["show_namespace_list"] = False
            form["show_content_filter"] = not form["show_content_filter"]

    def name_initial(files, uppercase=False, lowercase=False):
        """
        return a sorted list of first characters of subitem names,
        optionally all uppercased or lowercased.
        """
        initials = set()
        for item in files:
            initial = item.relname[0]
            if uppercase:
                initial = initial.upper()
            elif lowercase:
                initial = initial.lower()
            initials.add(initial)
        return sorted(list(initials))

    try:
        item = Item.create(item_name)  # when item_name='', it gives toplevel index
    except AccessDenied:
        abort(403)
    except FieldNotUniqueError:
        abort(404, item_name)

    with item:
        item_may = get_item_permissions(item_name, item)

        # request.args is a MultiDict instance, which degenerates into a normal single-valued dict on most
        # occasions (making the first value the *only* value for a specific key) unless explicitly told to
        # expose multiple values, e.g. calling items with multi=True.
        # See the Werkzeug documentation for more.

        selected_groups = form["contenttype"].value
        startswith = request.values.get("startswith")
        dirs, files = item.get_index(startswith, selected_groups, short=True)
        dirs_fullname = [x.fullname for x in dirs]
        initials = request.values.get("initials")
        if initials:
            initials = initials.split(",")
        else:
            initials = name_initial(files, uppercase=True)
        fqname = item.fqname
        if fqname.value == NAMESPACE_ALL:
            fqname = CompositeName(NAMESPACE_ALL, NAME_EXACT, "")
        item_names = item_name.split("/")
        ns_len = len(item.meta[NAMESPACE]) + 1 if item.meta[NAMESPACE] else 0

        # detect orphan subitems and make a list of their missing parents
        used_dirs = set()
        for file_ in files:
            if file_.fullname in dirs_fullname:
                used_dirs.add(file_.fullname)
        all_dirs = {x.fullname for x in dirs}
        missing_dirs = all_dirs - used_dirs

        if selected_groups:
            # there will likely be false missing_dirs caused by filter
            missing = set()
            for m_dir in missing_dirs:
                query = Term(NAME_EXACT, m_dir)
                metas = tuple(flaskg.unprotected_storage.search_meta(query, idx_name=LATEST_REVS, limit=1))
                if not metas:
                    missing.add(m_dir)
            missing_dirs = missing

        if item_name:
            what = ""
            if item.fqname.value == NAMESPACE_ALL:
                title = _("Global Index of All Namespaces")
            elif item.meta[NAMESPACE]:
                what = _("Namespace '{name}' ").format(name=item.meta[NAMESPACE])
                subitem = item_name[ns_len:]
                if subitem:
                    what = what + _("subitems '{item_name}'").format(item_name=subitem)
                title = _("Index of {what}").format(what=what)
            else:
                title = _("Index of subitems '{item_name}'").format(item_name=item_name)
        else:
            title = _("Global Index")

        return render_template(
            "index.html",
            title_name="Global Index",
            item_names=item_names,
            item_name=item_name,
            fqname=fqname,
            selected_names=selected_names,
            alias_names=alias_names,
            rejected_names=rejected_names,
            subitem_names=subitem_names,
            files=files,
            dirs=dirs,
            dirs_fullname=dirs_fullname,
            missing_dirs=missing_dirs,
            initials=initials,
            startswith=startswith,
            form=form,
            action=action,
            item=item,
            title=title,
            NAMESPACE_USERPROFILES=NAMESPACE_USERPROFILES,
            editors=editor_info_for_reports(),
            selected_groups=selected_groups,
            str=str,
            app=current_app,
            may=item_may,
        )


@frontend.route("/+mychanges")
def mychanges():
    """
    Returns the list of all revisions the current user has modified. The list is
    sorted in descending order by date-time and may be broken into pages
    based upon user or site settings for results-per-page.

    :returns: a page with all the items the current user has modified.
    """
    if flaskg.user.valid:
        results_per_page = flaskg.user.results_per_page
    else:
        flash(_("You must be logged in to see your changes."), "error")
        results_per_page = current_app.cfg.results_per_page
    # page_num is user-supplied; a non-numeric value falls back to the
    # default via the typed getter instead of raising ValueError
    page_num = max(request.values.get("page_num", 1, type=int), 1)

    query = Term(USERID, flaskg.user.itemid)
    if results_per_page:
        # Same sort as the page below so both share one filter pass.
        len_revs = flaskg.storage.search_results_size(
            query, idx_name=ALL_REVS, sortedby=[MTIME, REV_NUMBER], reverse=True
        )
        metas = flaskg.storage.search_meta_page(
            query,
            idx_name=ALL_REVS,
            sortedby=[MTIME, REV_NUMBER],
            reverse=True,
            pagenum=page_num,
            pagelen=results_per_page,
        )
        pages = (len_revs + results_per_page - 1) // results_per_page
        if page_num > pages:
            # user has entered bad page_num in url
            page_num = pages
    else:
        pages = 1
        metas = flaskg.storage.search_meta(
            query, idx_name=ALL_REVS, sortedby=[MTIME, REV_NUMBER], reverse=True, limit=None
        )

    my_changes = []
    for meta in metas:
        entry = {}
        for key in (MTIME, SIZE, REV_NUMBER, REVID, CONTENTTYPE):
            entry[key] = meta[key]
        entry[COMMENT] = meta.get(COMMENT, "")
        entry[FQNAMES] = gen_fqnames(meta)
        entry[PARENTID] = meta.get(PARENTID, "")
        entry[TRASH] = meta.get(TRASH, False)
        entry[SUMMARY] = meta.get(SUMMARY, False)
        entry[NAME_OLD] = meta.get(NAME_OLD, False)
        my_changes.append(entry)

    return render_template(
        "mychanges.html",
        title_name=_("My Changes"),
        headline=_("My Changes"),
        my_changes=my_changes,
        page_num=page_num,
        pages=pages,
        url=request.url.split("?")[0],
    )


def shorten_item_id(name, length=7):
    """
    Shorten IDs starting with @itemid/ to specified length,
    """
    if name.startswith("@itemid/"):
        return name[8 : 8 + length]
    return name


@frontend.route("/+forwardrefs/<itemname:item_name>")
def forwardrefs(item_name):
    """
    Returns the list of all links or transclusions of item item_name

    :param item_name: the name of the current item
    :type item_name: unicode
    :returns: a page with all the items linked from this item
    """
    refs = _forwardrefs(item_name)
    item_may = get_item_permissions(item_name, None)
    return render_template(
        "link_list_item_panel.html",
        item_name=item_name,
        fqname=split_fqname(item_name),
        headline=_("Items that are referred by '{item_name}'").format(item_name=shorten_item_id(item_name)),
        fq_names=split_fqname_list(refs),
        may=item_may,
    )


def _forwardrefs(item_name):
    """
    Returns a list with all names of items that get referenced from item_name

    :param item_name: the name of the current item
    :type item_name: unicode
    :returns: the list of all items which are referenced from this item
    """
    fqname = split_fqname(item_name)
    q = fqname.query
    rev = flaskg.storage.document(**q)
    if rev is None:
        refs = []
    else:
        refs = rev.meta.get(ITEMLINKS, []) + rev.meta.get(ITEMTRANSCLUSIONS, [])
    return set(refs)


@frontend.route("/+backrefs/<itemname:item_name>")
def backrefs(item_name):
    """
    Returns a list of all items that link or transclude item_name.

    :param item_name: the name of the current item
    :type item_name: unicode
    :returns: a page with all the items which link or transclude item_name
    """
    try:
        item = Item.create(item_name)
    except AccessDenied:
        abort(403)
    refs_here = _backrefs(item_name)
    item_may = get_item_permissions(item_name, None)
    return render_template(
        "link_list_item_panel.html",
        item=item,
        item_name=item_name,
        fqname=split_fqname(item_name),
        headline=_("Items which refer to '{item_name}'").format(item_name=shorten_item_id(item_name)),
        fq_names=refs_here,
        may=item_may,
    )


def _backrefs(item_name):
    """
    Returns a list with all names of items which reference item_name.

    :param item_name: the name of the item transcluded or linked
    :type item_name: unicode
    :returns: the list of all items which ref fq_name
    """
    q = Or([Term(ITEMTRANSCLUSIONS, item_name), Term(ITEMLINKS, item_name)])
    metas = flaskg.storage.search_meta(q)
    return {fqname for meta in metas for fqname in meta[FQNAMES]}


def _bookmark_start(value) -> datetime | None:
    """Return the naive UTC datetime for a bookmark timestamp, or None.

    Bookmark values come from the request or the user profile and may be
    absurdly large; datetime cannot represent those, so treat them as no
    bookmark rather than crashing with OverflowError.
    """
    try:
        return utcfromtimestamp(value)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


@frontend.route("/+history/<itemname:item_name>")
def history(item_name):
    fqname = split_fqname(item_name)
    try:
        item = Item.create(item_name)
    except AccessDenied:
        abort(403)
    if isinstance(item, NonExistent):
        abort(404, item_name)

    with item:
        item_is_deleted = flash_if_item_deleted(item_name, CURRENT, item)
        item_may = get_item_permissions(item_name, item)
        page_num = max(request.values.get("page_num", 1, type=int), 1)
        bookmark_time = request.values.get("bookmark", 0, type=int)
        if flaskg.user.valid:
            results_per_page = flaskg.user.results_per_page
        else:
            results_per_page = current_app.cfg.results_per_page
        # Query by itemid, not by the item's current name: a name-based query only
        # matches revisions indexed under that name, but renaming an item does not
        # retroactively update older revisions' indexed NAME. itemid is stable
        # across renames, so this finds the full history either way.
        terms = [Term(ITEMID, item.meta[ITEMID])]
        if bookmark_time:
            bookmark_start = _bookmark_start(bookmark_time)
            if bookmark_start is None:
                # out-of-range bookmark: drop it from the query and the display alike
                bookmark_time = 0
            else:
                terms.append(DateRange(MTIME, start=bookmark_start, end=None))
        query = And(terms)

        if results_per_page:
            # Same sort as the page below so both share one filter pass.
            len_revs = flaskg.storage.search_results_size(
                query, idx_name=ALL_REVS, sortedby=[MTIME, REV_NUMBER], reverse=True
            )
            metas = flaskg.storage.search_meta_page(
                query,
                idx_name=ALL_REVS,
                sortedby=[MTIME, REV_NUMBER],
                reverse=True,
                pagenum=page_num,
                pagelen=results_per_page,
            )
            pages = (len_revs + results_per_page - 1) // results_per_page
            if page_num > pages:
                page_num = pages
        else:
            pages = 1
            metas = flaskg.storage.search_meta(
                query, idx_name=ALL_REVS, sortedby=[MTIME, REV_NUMBER], reverse=True, limit=None
            )

        # get rid of the content value to save potentially big amounts of memory:
        history = []
        for meta in metas:
            entry = dict(meta)
            entry[FQNAMES] = gen_fqnames(meta)
            history.append(entry)
        trash = item.meta[TRASH] if TRASH in item.meta else False

        # avoid repeated IO to get user profile when same user edits this item multiple times
        editor_infos = {}  # userid: user_info
        for hist_meta in history:
            uid = hist_meta.get(USERID) or hist_meta.get(ADDRESS)
            if uid not in editor_infos:
                editor_infos[uid] = get_editor_info(hist_meta)
        flaskg.clock.start("renderrevs")
        ret = render_template(
            "history.html",
            fqname=fqname,
            item=item,
            item_name=item_name,
            history=history,
            page_num=page_num,
            pages=pages,
            editor_infos=editor_infos,
            bookmark_time=bookmark_time,
            NAME_EXACT=NAME_EXACT,
            len=len,
            trash=trash,
            item_is_deleted=item_is_deleted,
            may=item_may,
        )
        flaskg.clock.stop("renderrevs")
        return ret


def editor_info_for_reports():
    """
    Return a {userid:(name, email or False), } dict extracted from the userprofiles namespace.

    This is useful for history and index reports that show the last editor's name and email address.
    It avoids multiple calls to whoosh for same userid.
    """
    query = Term(NAMESPACE, NAMESPACE_USERPROFILES)
    metas = flaskg.unprotected_storage.search_meta(query, idx_name=LATEST_REVS, limit=None)
    editors = {}
    for meta in metas:
        email = meta.get(EMAIL, False) if meta.get(MAILTO_AUTHOR, False) else False
        editors[meta[ITEMID]] = (meta[NAME][0], email)
    return editors


@frontend.route("/<namespace>/+history")
@frontend.route("/+history", defaults=dict(namespace=NAMESPACE_DEFAULT), methods=["GET"])
def global_history(namespace):
    all_revs = bool(request.values.get("all"))  # no UI help, user must add ?all=1 to url
    idx_name = ALL_REVS if all_revs else LATEST_REVS

    if flaskg.user.valid:
        results_per_page = flaskg.user.results_per_page
    else:
        results_per_page = current_app.cfg.results_per_page

    page_num = max(request.values.get("page_num", 1, type=int), 1)
    fqname = CompositeName(NAMESPACE_ALL, NAME_EXACT, "")
    if namespace != NAMESPACE_ALL:
        terms = [Term(NAMESPACE, namespace)]
        fqname = split_fqname(namespace)
    else:
        terms = [Not(Term(NAMESPACE, NAMESPACE_USERPROFILES))]
    bookmark_time = flaskg.user.bookmark
    if bookmark_time is not None:
        bookmark_start = _bookmark_start(bookmark_time)
        if bookmark_start is None:
            # out-of-range stored bookmark: drop it from the query and the display alike
            bookmark_time = None
        else:
            terms.append(DateRange(MTIME, start=bookmark_start, end=None))
    query = And(terms)

    if results_per_page:
        # Same sort as the page below so both share one filter pass.
        len_revs = flaskg.storage.search_results_size(query, idx_name=idx_name, sortedby=[MTIME], reverse=True)
        metas = flaskg.storage.search_meta_page(
            query, idx_name=idx_name, sortedby=[MTIME], reverse=True, pagenum=page_num, pagelen=results_per_page
        )
        pages = (len_revs + results_per_page - 1) // results_per_page
        if page_num > pages:
            page_num = pages
    else:
        pages = 1
        metas = flaskg.storage.search_meta(query, idx_name=idx_name, sortedby=[MTIME], reverse=True, limit=None)
    # Group by date
    history = []
    day_history = namedtuple("day_history", ["day", "entries"])
    prev_date = "0000-00-00"
    dh = day_history(prev_date, [])  # dummy
    for meta in metas:
        meta[MTIME] = int(meta[MTIME].replace(tzinfo=timezone.utc).timestamp())
        meta[FQNAMES] = gen_fqnames(meta)
        rev_date = show_time.format_date(meta[MTIME])
        if rev_date == prev_date:
            dh.entries.append(meta)
        else:
            history.append(dh)
            dh = day_history(rev_date, [meta])
            prev_date = rev_date
    else:
        history.append(dh)
    del history[0]  # kill the dummy
    title_name = _("Global History")
    if namespace == NAMESPACE_ALL:
        title = _("Global History of All Namespaces")
    elif namespace:
        title = _("History of Namespace '{namespace}'").format(namespace=namespace)
    else:
        title = _("Global History")
    current_timestamp = int(time.time())
    return render_template(
        "global_history.html",
        title_name=title_name,
        history=history,
        current_timestamp=current_timestamp,
        bookmark_time=bookmark_time,
        fqname=fqname,
        title=title,
        int=int,
        page_num=page_num,
        pages=pages,
        url=request.url.split("?")[0],
    )


def _compute_item_sets(wanted=False):
    """
    compute sets of existing, linked, transcluded and no-revision item fqnames
    """
    linked = set()
    transcluded = set()
    existing = set()
    who_wants = {}
    query = And([Not(Term(NAMESPACE, NAMESPACE_USERPROFILES)), Not(Term(TRASH, True))])
    # no sortedby: the results only go into sets, and sorting by a field without a column walks the whole index
    metas = flaskg.storage.search_meta(query, idx_name=LATEST_REVS, limit=None)
    if wanted:
        for meta in metas:
            existing |= set(meta[FQNAMES])
            linked.update(meta.get(ITEMLINKS, []))
            transcluded.update(meta.get(ITEMTRANSCLUSIONS, []))
            # who_wants needed by wanted_items, may add a few seconds of processing time for larger wikis
            for name in meta.get(ITEMLINKS, []):
                who_wants[name] = who_wants.get(name, []) + [meta[FQNAMES][0].fullname]
            for name in meta.get(ITEMTRANSCLUSIONS, []):
                who_wants[name] = who_wants.get(name, []) + [meta[FQNAMES][0].fullname]
    else:
        for meta in metas:
            existing |= set(meta[FQNAMES])
            linked.update(meta.get(ITEMLINKS, []))
            transcluded.update(meta.get(ITEMTRANSCLUSIONS, []))
    return existing, set(split_fqname_list(linked)), set(split_fqname_list(transcluded)), who_wants


def split_fqname_list(names):
    """
    Converts a list of names to a list of fqnames.
    """
    return [split_fqname(name) for name in names]


@frontend.route("/+wanteds")
def wanted_items():
    """
    Returns a list view of non-existing items that are linked to or
    transcluded by other items. Also returns the names of items
    having the links or transclusions.

    A second way of finding the items with the referred to links, is to
    use the backrefs functionality of the item in question. A UI backrefs
    link may not be present in all themes.
    """
    existing, linked, transcluded, who_wants = _compute_item_sets(wanted=True)
    referred = linked | transcluded
    wanteds = referred - existing
    title_name = _("Wanted Items")
    return render_template(
        "wanteds.html", headline=_("Wanted Items"), title_name=title_name, who_wants=who_wants, fq_names=wanteds
    )


@frontend.route("/+orphans")
def orphaned_items():
    """
    Return a list view of existing items not being linked or transcluded
    by any other item (which makes them sometimes not discoverable).
    """
    existing, linked, transcluded, who_wants = _compute_item_sets()
    referred = linked | transcluded
    orphans = existing - referred
    title_name = _("Orphaned Items")
    return render_template(
        "link_list_no_item_panel.html", title_name=title_name, headline=_("Orphaned Items"), fq_names=orphans
    )


@frontend.route("/+quicklink/<itemname:item_name>")
def quicklink_item(item_name):
    """Add/Remove the current wiki page to/from the user quicklinks"""
    user = flaskg.user
    msg = None
    if not user.valid:
        msg = _("You must login to use this action: {action}.").format(action="quicklink/quickunlink"), "error"
    elif not flaskg.user.is_quicklinked_to([item_name]):
        if not user.quicklink(item_name):
            msg = _("A quicklink to this page could not be added for you."), "error"
    else:
        if not user.quickunlink(item_name):
            msg = _("Your quicklink to this page could not be removed."), "error"
    if msg:
        flash(*msg)
    return redirect(url_for_item(item_name))


@frontend.route("/+subscribe/<itemname:item_name>")
def subscribe_item(item_name):
    """Add/Remove the current wiki item to/from the user's subscriptions"""
    user = flaskg.user
    msg = None
    try:
        item = Item.create(item_name)
    except AccessDenied:
        abort(403)
    if isinstance(item, NonExistent):
        abort(404, item_name)
    if not user.valid:
        msg = _("You must login to use this action: {action}.").format(action="subscribe/unsubscribe"), "error"
    elif not user.may.read(item_name):
        msg = _("You are not allowed to subscribe to an item you may not read."), "error"
    elif user.is_subscribed_to(item):
        # Try to unsubscribe
        if not user.unsubscribe(ITEMID, item.meta[ITEMID]):
            msg = (
                _("Can't remove the subscription! You are subscribed to this page, but not by itemid.")
                + " "
                + _("Please edit the subscription in your settings."),
                "error",
            )
    else:
        # Try to subscribe
        if not user.subscribe(ITEMID, item.meta[ITEMID]):
            msg = _("You could not get subscribed to this item."), "error"
    if msg:
        flash(*msg)
    return redirect(url_for_item(item_name))


class ValidRegistration(Validator):
    """Validator for a valid registration form"""

    passwords_mismatch_msg = L_("The passwords do not match.")

    def validate(self, element, state):
        if not (
            element["username"].valid
            and element["password1"].valid
            and element["password2"].valid
            and element["email"].valid
        ):
            return False
        if element["password1"].value != element["password2"].value:
            return self.note_error(element, state, "passwords_mismatch_msg")
        return True


class RegistrationForm(Form):
    """a simple user registration form"""

    name = "register"

    username = RequiredText.using(label=L_("Username")).with_properties(
        autocomplete="username", autofocus=True, placeholder=L_("The login username you want to use")
    )
    password1 = RequiredPassword.with_properties(
        autocomplete="new-password", placeholder=L_("The login password you want to use")
    )
    password2 = RequiredPassword.with_properties(
        autocomplete="new-password", placeholder=L_("Repeat the same password")
    )
    email = YourEmail
    submit_label = L_("Register")

    validators = [ValidRegistration()]


def _using_moin_auth():
    """Check if MoinAuth is being used for authentication.

    Only then users can register with moin or change their password via moin.
    """
    from moin.auth import MoinAuth

    for auth in current_app.cfg.auth:
        if isinstance(auth, MoinAuth):
            return True
    return False


@frontend.route("/+register", methods=["GET", "POST"])
def register():
    if current_app.cfg.registration_only_by_superuser and not getattr(flaskg.user.may, SUPERUSER)():
        # deny registration to bots
        abort(404)

    if not _using_moin_auth():
        return Response("No MoinAuth in auth list", 403)

    title_name = _("Register")
    template = "register.html"
    FormClass = RegistrationForm

    if request.method in ["GET", "HEAD"]:
        form = FormClass.from_defaults()
    elif request.method == "POST":
        form = FormClass.from_flat(request.form)
        if form.validate():
            user_kwargs = {
                "username": form["username"].value,
                "password": form["password1"].value,
                "email": form["email"].value,
            }
            if current_app.cfg.user_email_verification:
                user_kwargs["is_disabled"] = True
                user_kwargs["verify_email"] = True
            try:
                msg = create_user(**user_kwargs)
            except LockError:
                # Indexing a new profile can raise LockError past the
                # writer budget. Report it as a busy moment, not a 500;
                # the store rolled the new profile back, so a retry
                # starts clean.
                logger.warning("registration failed: index write lock contention")
                msg = _("The wiki is currently very busy, please try again in a moment.")
            if msg:
                flash(msg, "error")
            else:
                if current_app.cfg.user_email_verification:
                    user = User(auth_username=user_kwargs["username"])
                    try:
                        is_ok, msg = user.mail_email_verification()
                    except LockError:
                        # Roll back the profile created above: it is this
                        # request's own new account, still disabled and
                        # unverifiable without the token this save failed
                        # to store, and leaving it would answer the retry
                        # with "already belongs to somebody else".
                        item = current_app.storage.get_item(itemid=user.profile[ITEMID])
                        rev = item.get_revision(user.profile[REVID])
                        with current_app.storage.ix[ALL_REVS].searcher() as searcher:
                            destroy_data = len(list(searcher.document_numbers(**{DATAID: rev.meta[DATAID]}))) == 1
                        item.discard_revision(rev.revid, rev.backend_name, destroy_data=destroy_data)
                        logger.warning("registration failed: index write lock contention")
                        flash(_("The wiki is currently very busy, please try again in a moment."), "error")
                        return redirect(url_for(".show_blank"))
                    if is_ok:
                        flash(_("Account verification required, please see the email we sent to your address."), "info")
                    else:
                        flash(
                            _(
                                'An error occurred while sending the verification email: "{message}" '
                                "Please contact an administrator to activate your account."
                            ).format(message=msg),
                            "error",
                        )
                else:
                    flash(_("Account created, please log in now."), "info")
                return redirect(url_for(".show_blank"))

    return render_template(template, title_name=title_name, form=form)


@frontend.route("/+verifyemail", methods=["GET"])
def verifyemail():
    user = token = None
    if "username" in request.values and "token" in request.values:
        user = User(auth_username=request.values["username"])
        token = request.values["token"]
    success = False
    if user and token and user.validate_recovery_token(token):
        try:
            unvalidated_email = user.profile[EMAIL_UNVALIDATED]
        except KeyError:
            unvalidated_email = None
        if not unvalidated_email:
            msg = _("Your username and/or token is invalid!")
        elif current_app.cfg.user_email_unique and search_users(**{EMAIL: unvalidated_email}):
            msg = _("This email is already in use.")
        else:
            if user.disabled:
                user.profile[DISABLED] = False
                msg = _("Your account has been activated, you can log in now.")
            else:
                msg = _("Your new email address has been confirmed.")
            user.profile[EMAIL] = unvalidated_email
            del user.profile[EMAIL_UNVALIDATED]
            try:
                del user.profile[RECOVERPASS_KEY]
            except KeyError:
                pass
            success = True
    else:
        msg = _("Your username and/or token is invalid!")
    if success:
        user.save()
        flash(msg, "info")
    else:
        flash(msg, "error")
    return redirect(url_for(".show_root"))


class ValidLostPassword(Validator):
    """Validator for a valid lost password form"""

    name_or_email_needed_msg = L_("Your user name or your email address is needed.")

    def validate(self, element, state):
        if not (
            element["username"].valid and element["username"].value or element["email"].valid and element["email"].value
        ):
            return self.note_error(element, state, "name_or_email_needed_msg")

        return True


class PasswordLostForm(Form):
    """a simple password lost form"""

    name = "lostpass"

    username = OptionalText.using(label=L_("Name")).with_properties(placeholder=L_("Your login name"))
    email = YourEmail.using(optional=True)
    submit_label = L_("Recover password")

    validators = [ValidLostPassword()]


@frontend.route("/+lostpass", methods=["GET", "POST"])
def lostpass():
    title_name = _("Lost Password")

    if not _using_moin_auth():
        return Response("No MoinAuth in auth list", 403)

    if request.method in ["GET", "HEAD"]:
        form = PasswordLostForm.from_defaults()
    elif request.method == "POST":
        form = PasswordLostForm.from_flat(request.form)
        if form.validate():
            user = None
            username = form["username"].value
            if username:
                user = User(auth_username=username)
            email = form["email"].value
            if form["email"].valid and email:
                users = search_users(email=email)
                user = users and User(users[0].meta[ITEMID])
            if user and user.valid:
                is_ok, msg = user.mail_password_recovery()
                if not is_ok:
                    flash(msg, "error")
            flash(_("If this account exists, you will be notified."), "info")
            return redirect(url_for(".show_blank"))
    return render_template("lostpass.html", title_name=title_name, form=form)


class ValidPasswordRecovery(Validator):
    """Validator for a valid password recovery form"""

    passwords_mismatch_msg = L_("The passwords do not match.")
    password_problem_msg = L_("New password is unacceptable, could not get processed.")

    def validate(self, element, state):
        if element["password1"].value != element["password2"].value:
            return self.note_error(element, state, "passwords_mismatch_msg")

        password = element["password1"].value
        try:
            current_app.cfg.cache.pwd_hasher.hash(password)
        except (ValueError, TypeError):
            return self.note_error(element, state, "password_problem_msg")

        return True


class PasswordRecoveryForm(Form):
    """a simple password recovery form"""

    name = "recoverpass"

    username = RequiredText.using(label=L_("Name")).with_properties(placeholder=L_("Your login name"))
    token = RequiredText.using(label=L_("Recovery token")).with_properties(
        placeholder=L_("The recovery token that has been sent to you")
    )
    password1 = RequiredPassword.using(label=L_("New password")).with_properties(
        autocomplete="new-password", placeholder=L_("The login password you want to use")
    )
    password2 = RequiredPassword.using(label=L_("New password (repeat)")).with_properties(
        autocomplete="new-password", placeholder=L_("Repeat the same password")
    )
    submit_label = L_("Change password")

    validators = [ValidPasswordRecovery()]


@frontend.route("/+recoverpass", methods=["GET", "POST"])
def recoverpass():
    title_name = _("Recover Password")

    if not _using_moin_auth():
        return Response("No MoinAuth in auth list", 403)

    if request.method in ["GET", "HEAD"]:
        form = PasswordRecoveryForm.from_defaults()
        form.update(request.values)
    elif request.method == "POST":
        form = PasswordRecoveryForm.from_flat(request.form)
        if form.validate():
            user = User(auth_username=form["username"].value)
            if user and user.valid and user.apply_recovery_token(form["token"].value, form["password1"].value):
                flash(_("Your password has been changed, you can log in now."), "info")
            else:
                flash(_("Your token is invalid!"), "error")
            return redirect(url_for(".show_blank"))
    return render_template("recoverpass.html", title_name=title_name, form=form)


class ValidLogin(Validator):
    """
    Login validator
    """

    moin_fail_msg = L_("Either your username or password was invalid.")

    def validate(self, element, state):
        # get the result from the other validators
        moin_valid = element["username"].valid and element["password"].valid

        # none of them was valid
        if not moin_valid:
            return False
        # got our user!
        if flaskg.user.valid:
            return True
        # no valid user -> show appropriate message
        else:
            if not moin_valid:
                return self.note_error(element, state, "moin_fail_msg")


class LoginForm(Form):
    """
    Login form
    """

    name = "login"

    username = RequiredText.using(label=L_("Username"), optional=False).with_properties(
        autocomplete="username", autofocus=True
    )
    password = RequiredPassword.with_properties(autocomplete="current-password")
    persistent = Checkbox.using(label=_("Remember me"), default=False)
    nexturl = Hidden.using(default="")
    # This field results in a login_submit field in the POST form, which is in
    # turn looked for by setup_user() in app.py as marker for login requests.
    submit = Hidden.using(default="1")
    submit_label = L_("Log in")

    validators = [ValidLogin()]


@frontend.route("/+login", methods=["GET", "POST"])
def login():
    title_name = _("Login")
    if request.method in ["GET", "HEAD"]:
        form = LoginForm.from_defaults()
        next_url = request.referrer or url_for(".show_root")
        if not next_url.startswith(request.host_url) or "/+" in next_url:
            next_url = url_for(".show_root")
        form["nexturl"].set(next_url)
        for authmethod in current_app.cfg.auth:
            hint = authmethod.login_hint()
            if hint:
                flash(hint, "info")
    elif request.method == "POST":
        form = LoginForm.from_flat(request.form)
        if form.validate():
            flash(_("You are logged in."), "info")
            nexturl = str(form["nexturl"])
            # nexturl is a hidden form field fed from arbitrary POST data.
            # Only honour it when it points back into this wiki; a crafted
            # value would otherwise open-redirect a freshly-authenticated
            # user off-site after login.
            if not nexturl.startswith(request.host_url) or "/+" in nexturl:
                nexturl = url_for(".show_root")
            return redirect(nexturl)
        # this is executed when login fails due to bad ID or pw - app.py > def setup_user does successful logins
        for msg in flaskg._login_messages:
            # flash the error messages for failed login
            flash(msg, "error")
    return render_template(
        "login.html", title_name=title_name, login_inputs=current_app.cfg.auth_login_inputs, form=form
    )


@frontend.route("/+logout")
def logout():
    flash(_("You are logged out."), "info")
    flaskg.user.logout_session()
    next_url = request.referrer or url_for(".show_root")
    if not next_url.startswith(request.host_url) or "/+" in next_url:
        next_url = url_for(".show_root")
    return redirect(next_url)


class ValidChangePass(Validator):
    """Validator for a valid password change"""

    passwords_mismatch_msg = L_("The passwords do not match.")
    current_password_wrong_msg = L_("The current password was wrong.")
    password_problem_msg = L_("New password is unacceptable, could not get processed.")

    def validate(self, element, state):
        password_not_accepted_msg = L_("New password not acceptable: ")

        if not (element["password_current"].valid and element["password1"].valid and element["password2"].valid):
            return False

        if not User(name=flaskg.user.name, password=element["password_current"].value).valid:
            return self.note_error(element, state, "current_password_wrong_msg")

        if element["password1"].value != element["password2"].value:
            return self.note_error(element, state, "passwords_mismatch_msg")

        password = element["password1"].value
        pw_checker = current_app.cfg.password_checker
        if pw_checker:
            pw_error = pw_checker(flaskg.user.name[0], password)
            if pw_error:
                return self.note_error(element, state, message=password_not_accepted_msg + pw_error)
        try:
            current_app.cfg.cache.pwd_hasher.hash(password)
        except (ValueError, TypeError):
            return self.note_error(element, state, "password_problem_msg")
        return True


class UserSettingsPasswordForm(Form):
    form_name = "usersettings_password"
    validators = [ValidChangePass()]

    password_current = RequiredPassword.using(label=L_("Current Password")).with_properties(
        autocomplete="current-password", placeholder=L_("Your current login password")
    )
    password1 = RequiredPassword.using(label=L_("New password")).with_properties(
        autocomplete="new-password", placeholder=L_("The login password you want to use")
    )
    password2 = RequiredPassword.using(label=L_("New password (repeat)")).with_properties(
        autocomplete="new-password", placeholder=L_("Repeat the same password")
    )
    submit_label = L_("Change password")


class UserSettingsNotificationForm(Form):
    form_name = "usersettings_notification"
    email = YourEmail
    submit_label = L_("Save")


class UserSettingsQuicklinksForm(Form):
    """
    No validation is performed as lots of things are valid, existing items, non-existing items,
    external links, mailto, external wiki links ...
    """

    form_name = "usersettings_quicklinks"
    quicklinks = Quicklinks
    submit_label = L_("Save")


class UserSettingsOptionsForm(Form):
    form_name = "usersettings_options"
    iso_8601 = Checkbox.using(label=L_("Always use ISO 8601 date-time format"))
    mailto_author = Checkbox.using(label=L_("Publish my email (not my wiki homepage) in author info"))
    edit_on_doubleclick = Checkbox.using(label=L_("Open editor on double click"))
    use_html_editor = Checkbox.using(label=L_("Use HTML editor"))
    use_markdown_editor = Checkbox.using(label=L_("Use Markdown editor"))
    scroll_page_after_edit = Checkbox.using(label=L_("Scroll page after edit"))
    show_comments = Checkbox.using(label=L_("Show comment sections"))
    disabled = Checkbox.using(label=L_("Disable this account forever"))
    submit_label = L_("Save")


class ValidSubscriptions(Validator):
    """Validator for a subscriptions change"""

    def validate(self, element, state):
        # TODO: is additional validation for namespaces, itemids, names, or name prefixes needed?
        invalid_subscription_msg = L_("Invalid subscription syntax: ")
        invalid_keyword = L_("Invalid keyword: ")
        invalid_re_expression = L_("Invalid RE syntax: ")
        errors = []
        for subscription in element.value["subscriptions"]:
            try:
                keyword, value = subscription.split(":", 1)
            except ValueError:
                errors.append(invalid_subscription_msg + subscription)
                continue
            if keyword == ITEMID:
                continue
            if keyword not in (NAME, NAMEPREFIX, TAGS, NAMERE):
                errors.append(invalid_keyword + subscription)
                continue
            try:
                namespace, pattern = value.split(":", 1)
            except ValueError:
                errors.append(invalid_subscription_msg + subscription)
                continue
            if keyword == NAMERE:
                try:
                    pattern = re.compile(pattern, re.U)
                except re.error:
                    errors.append(invalid_re_expression + subscription)
                    continue
        if errors:
            return self.note_error(element, state, message=", ".join(errors))
        return True


class FileNameValidator(Validator):
    """
    Validator ensuring a form control contains a valid file base name
    """

    element_name: str = ""

    def validate(self, element, state):
        if not self.element_name or self.element_name not in element:
            raise RuntimeError("form element_name not configured or not found.")
        if not element[self.element_name].valid:
            return False
        filename = element[self.element_name].value
        base_file_name = os.path.basename(filename)
        if (
            filename != base_file_name
            or len(base_file_name) > 255
            or any(char in '<>:"/\\|?*' for char in base_file_name)
        ):
            return self.note_error(element, state, message="CSS file name is invalid.")
        return True


class UserSettingsSubscriptionsForm(Form):
    form_name = "usersettings_subscriptions"
    subscriptions = Subscriptions
    submit_label = L_("Save")

    validators = [ValidSubscriptions()]


@frontend.route("/+usersettings", methods=["GET", "POST"])
def usersettings():
    # TODO use ?next=next_location check if target is in the wiki and not outside domain
    title_name = _("User Settings")

    # werkzeug 1.0.0 dropped support for request.is_xhr,
    # was True if the request was triggered via a JavaScript XMLHttpRequest
    # TODO: maybe "is_xhr = request.method == 'POST'" would work
    is_xhr = request.accept_mimetypes.best in ("application/json", "text/javascript")

    class ValidUserSettingsPersonal(Validator):
        """Validator for settings personal change, name, display-name"""

        def validate(self, element, state):
            invalid_id_in_use_msg = L_("This name is already in use: ")
            invalid_character_msg = L_("The Display-Name contains invalid characters: ")
            invalid_character_message = L_("The Username contains invalid characters: ")
            errors = []
            if set(form["name"].value) != set(flaskg.user.name):
                new_names = set(form["name"].value) - set(flaskg.user.name)
                for name in new_names:
                    if search_users(**{NAME_EXACT: name}):
                        # duplicate name
                        errors.append(invalid_id_in_use_msg + name)
                if not normalize_username(name) == name:
                    errors.append(invalid_character_message + name)
            display_name = form[DISPLAY_NAME].value
            if display_name:
                if not normalize_username(display_name) == display_name:
                    errors.append(invalid_character_msg + display_name)
            if errors:
                return self.note_error(element, state, message=", ".join(errors))
            return True

    # these forms can't be global because we need app object, which is only available within a request:
    class UserSettingsPersonalForm(Form):
        form_name = "usersettings_personal"
        name = Names.using(label=L_("Usernames")).with_properties(
            autocomplete="username", placeholder=L_("The login usernames you want to use")
        )
        display_name = OptionalText.using(label=L_("Display-Name")).with_properties(
            placeholder=L_("Your display name (optional, rarely used)")
        )
        # _timezones_keys = sorted(Locale('en').time_zones.keys())
        _timezones_keys = [str(tz) for tz in pytz.common_timezones]
        timezone = Select.using(label=L_("Timezone")).out_of((e, e) for e in _timezones_keys)
        _supported_locales = current_app.extensions["babel"].instance.list_translations()
        locale = Select.using(label=L_("Locale")).out_of(
            [("auto", "---")] + [(str(locale), locale.display_name) for locale in _supported_locales], sort_by=1
        )
        submit_label = L_("Save")

        validators = [ValidUserSettingsPersonal()]

    class UserSettingsUIForm(Form):
        form_name = "usersettings_ui"
        available_themes = [(str(t.identifier), t.name) for t in get_themes_list()]
        available_themes.insert(0, ("", _("(System Default)")))
        theme_name = RadioChoice.using(label=L_("Theme name"), optional=True).with_properties(choices=available_themes)

        css_file = OptionalText.using(label=L_("User CSS file"), optional=True).with_properties(
            placeholder=L_("Give the PATHNAME of your individual CSS file (optional)")
        )

        edit_rows = Natural.using(label=L_("Number rows in edit textarea")).with_properties(
            placeholder=L_("Editor textarea height (0=auto)")
        )
        results_per_page = Natural.using(label=L_("History results per page")).with_properties(
            placeholder=L_("Number of results per page (0=no paging)")
        )
        submit_label = L_("Save")
        validators = [FileNameValidator(element_name="css_file")]

    form_classes = dict(
        personal=UserSettingsPersonalForm,
        password=UserSettingsPasswordForm,
        notification=UserSettingsNotificationForm,
        ui=UserSettingsUIForm,
        quicklinks=UserSettingsQuicklinksForm,
        options=UserSettingsOptionsForm,
        subscriptions=UserSettingsSubscriptionsForm,
    )
    forms = dict()

    if not flaskg.user.valid:
        return redirect(url_for(".login"))

    if request.method == "POST":
        part = request.form.get("part")
        if part not in form_classes:
            # the current part does not exist
            if is_xhr:
                # if the request is made via XHR, we return 404 Not Found
                abort(404)
            # otherwise we basically fall back to a normal GET request
            part = None

        if part:
            # create form object from request.form
            form = form_classes[part].from_flat(request.form)

            # save response to a dict as we can't use HTTP redirects or flash() for XHR requests
            response: dict[str, Any] = {"part": part, "values": [], "flash": [], "redirect": None}

            if form.validate():
                # successfully modified everything
                success = True
                if part == "password":
                    flaskg.user.set_password(form["password1"].value)
                    flaskg.user.save()
                    response["flash"].append((_("Your password has been changed."), "info"))
                else:
                    if part == "notification":
                        if (
                            form["email"].value != flaskg.user.email
                            and search_users(**{EMAIL: form["email"].value})
                            and current_app.cfg.user_email_unique
                        ):
                            # duplicate email
                            response["flash"].append((_("This email is already in use"), "error"))
                            success = False
                    if success:
                        user_old_email = flaskg.user.email
                        d = dict(form.value)
                        for k, v in d.items():
                            if k == "locale" and v == "auto":
                                v = None  # None means "auto-detect language from http headers"
                            flaskg.user.profile[k] = v
                        if (
                            part == "notification"
                            and current_app.cfg.user_email_verification
                            and form["email"].value != user_old_email
                        ):
                            flaskg.user.profile[EMAIL] = user_old_email
                            flaskg.user.profile[EMAIL_UNVALIDATED] = form["email"].value
                            # send verification mail
                            is_ok, msg = flaskg.user.mail_email_verification()
                            if is_ok:
                                response["flash"].append(
                                    (
                                        _(
                                            "A confirmation email has been sent to your "
                                            "newly configured email address."
                                        ),
                                        "info",
                                    )
                                )
                                response["redirect"] = url_for(".show_root")
                            else:
                                # sending the verification email didn't work.
                                # delete the unvalidated email and alert the user.
                                del flaskg.user.profile[EMAIL_UNVALIDATED]
                                response["flash"].append(
                                    (
                                        _(
                                            "Your email address was not changed because sending the "
                                            "verification email failed. Please try again later."
                                        ),
                                        "error",
                                    )
                                )
                        else:
                            try:
                                flaskg.user.save()
                            except ValueError as err:
                                response["flash"].append((str(err), "error"))

            else:
                # validation failed
                response["flash"].append((_("Nothing saved."), "error"))

            if not response["flash"]:
                # if no flash message was added until here, we add a generic success message
                msg = _("Your changes have been saved.")
                response["flash"].append((msg, "info"))

            if is_xhr:
                # if it is a XHR request, set the form values in the response object
                # and send the response encoded as an JSON object
                response["values"] = form.flatten()
                return jsonify(**response)

            # if it is not a XHR request but there is an redirect pending, we use a normal HTTP redirect
            if response["redirect"] is not None:
                # if we redirect, we just flash() the messages normally
                for f in response["flash"]:
                    flash(*f)
                return redirect(response["redirect"])

            # if the view did not return until here, we add the current form to the forms dict
            # and continue with rendering the normal template
            forms[part] = form

    # initialize all remaining forms
    for p, FormClass in form_classes.items():
        if p not in forms:
            forms[p] = FormClass.from_object(flaskg.user)

    return render_template("usersettings.html", title_name=title_name, form_objs=forms)


def repeat_flash_msg(msg, level):
    """
    Add a flash message to flask session. The message will be re-flashed by the next transaction.
    """
    if FLASH_REPEAT not in session:
        session[FLASH_REPEAT] = []
    session[FLASH_REPEAT].append((msg, level))


@frontend.route("/+bookmark")
def bookmark():
    """set bookmark (in time) for recent changes (or delete them)"""
    if flaskg.user.valid:
        timestamp = request.values.get("time")
        if timestamp is not None:
            if timestamp == "del":
                tm = None
            else:
                try:
                    tm = int(timestamp)
                except ValueError:
                    tm = int(time.time())
        else:
            tm = int(time.time())
        flaskg.user.bookmark = tm
    else:
        flash(_("You must log in to use bookmarks."), "error")
    return redirect(url_for(".global_history"))


def get_revs():
    """
    get 2 revids from values
    """
    rev1 = request.values.get("rev1")
    rev2 = request.values.get("rev2")
    if rev1 is None:
        # we require at least rev1
        abort(404)
    if rev2 is None:
        # rev2 is optional, use current rev if not given
        rev2 = CURRENT
    return rev1, rev2


@frontend.route("/+diffraw/<itemname:item_name>")
def diffraw(item_name):
    # TODO get_item and get_revision calls may raise an AccessDenied.
    #      If this happens for get_item, don't show the diff at all
    #      If it happens for get_revision, we may just want to skip that rev in the list
    # TODO verify if it does crash when the item does not exist
    try:
        item = flaskg.storage[item_name]
    except AccessDenied:
        abort(403)
    rev1, rev2 = get_revs()
    return _diff_raw(item, rev1, rev2)


@frontend.route("/+diff/<itemname:item_name>")
def diff(item_name):
    """
    Return an html fragment displaying an item diff and a rendered item revision.

    If call is made from a namespace Global History by a logged-in user who has
    set a bookmark, then the diff is made between the current revision and the
    revision just prior to the user's bookmark date-time or the oldest revision available.

    If the user is not logged-in or has no bookmark, then the call from Global history
    will pass the 2 most recent revision IDs to be compared. If a call is made from
    Item History or from a Diff display then the two revision IDs selected by the user
    will be processed.

    The revision list used for this diff is looked up by itemid, so it
    includes history from before an item rename regardless of whether
    item_name in the URL is a name or an "@itemid/..." reference.
    """
    fqname = split_fqname(item_name)
    try:
        item = Item.create(item_name)
    except AccessDenied:
        abort(403)
    if isinstance(item, NonExistent):
        abort(404, item_name)

    with item:
        bookmark_time = request.values.get("bookmark", 0, type=int)
        # Query by itemid, not by the item's current name: a name-based query only
        # matches revisions indexed under that name, but renaming an item does not
        # retroactively update older revisions' indexed NAME. itemid is stable
        # across renames, so this finds the full history either way.
        query = Term(ITEMID, item.meta[ITEMID])
        metas = flaskg.storage.search_meta(
            query, idx_name=ALL_REVS, sortedby=[MTIME, REV_NUMBER], reverse=True, limit=None
        )
    item = flaskg.storage.get_item(**fqname.query)
    metas = [(int(meta[MTIME].replace(tzinfo=timezone.utc).timestamp()), meta[REVID], meta[ITEMID]) for meta in metas]
    if not metas:
        abort(404)
    # we do not do diffs across item IDs should an item be deleted and recreated with same name
    item_id = metas[0][2]
    rev_ids = [x[1] for x in metas if x[2] == item_id]
    rev_ids.reverse()
    if bookmark_time:
        # try to find the latest rev1 before user's bookmark <date-time>
        for mtime, revid, item_id in metas:
            if mtime <= int(bookmark_time):
                rev1 = revid
                break
        else:
            rev1 = metas[-1][1]  # if we didn't find a rev, we just take oldest rev we have
        rev2 = metas[0][1]  # and compare it with the current revision
    else:
        # otherwise we try get the 2 revids directly
        rev1 = request.values.get("rev1")
        rev2 = request.values.get("rev2")
        if rev1 not in rev_ids:
            if len(metas) > 1:
                rev1 = metas[1][1]  # take second newest rev
            else:
                rev1 = metas[0][1]  # we will compare rev to itself
                flash(_("There is only one revision eligible for diff."), "info")
        if rev2 not in rev_ids:
            rev2 = metas[0][1]  # the newest rev we have
    return _diff(item, rev1, rev2, fqname, rev_ids)


def _common_type(ct1, ct2):
    if ct1 == ct2:
        # easy, exactly the same content type, call do_diff for it
        commonmt = ct1
    else:
        major1 = ct1.split("/")[0]
        major2 = ct2.split("/")[0]
        if major1 == major2:
            # at least same major mimetype, use common base item class
            commonmt = major1 + "/"
        else:
            # nothing in common
            commonmt = ""
    return commonmt


def _crash(item, oldrev, newrev):
    """This is called from several places, need to handle passed message"""
    error_id = uuid.uuid4()
    logger.exception(f"An exception happened in render_data (error_id = {error_id} ):")
    return render_template(
        "crash_view.html",
        server_time=time.strftime("%Y-%m-%d %H:%M:%S %Z"),
        url=request.url,
        error_id=error_id,
        oldrev=oldrev,
        newrev=newrev,
        fqname=item.fqname,
        item=item,
    )


def _diff(item, revid1, revid2, fqname, rev_ids):
    """
    Return html fragment containing formatted diff and rendered item revision
    defined by revid2.
    """
    try:
        oldrev = item[revid1]
        newrev = item[revid2]
    except KeyError:
        abort(404)
    if oldrev.meta[MTIME] > newrev.meta[MTIME]:
        # within diff, always place oldest on left, newest on right
        oldrev, newrev = newrev, oldrev
        revid1, revid2 = revid2, revid1
    common_ct = _common_type(oldrev.meta[CONTENTTYPE], newrev.meta[CONTENTTYPE])

    if common_ct:
        try:
            item = Item.create(fqname.fullname, contenttype=common_ct, rev_id=newrev.revid)
        except AccessDenied:
            abort(403)

        # if there are many revisions, create rev_links dict with links to older and newer revisions on diff display
        rev_links = {}
        if len(rev_ids) > 2:
            rev1_idx = rev_ids.index(revid1)
            rev2_idx = rev_ids.index(revid2)
            if rev1_idx > 0:
                rev_links["r1_oldest"] = rev_ids[0]
                rev_links["r1_older"] = rev_ids[rev1_idx - 1]
            if rev2_idx > rev1_idx + 1:
                rev_links["r1_newer"] = rev_ids[rev1_idx + 1]
            end = len(rev_ids) - 1
            if rev2_idx < end:
                rev_links["r2_newer"] = rev_ids[rev2_idx + 1]
                rev_links["r2_newest"] = rev_ids[-1]
            if rev2_idx > rev1_idx + 1:
                rev_links["r2_older"] = rev_ids[rev2_idx - 1]
        if rev_links:
            rev_links["revid1"] = revid1
            rev_links["revid2"] = revid2

        try:
            diff_html = safe_markup(item.content.render_data_diff(oldrev, newrev, rev_links=rev_links, fqname=fqname))
        except Exception:
            return _crash(item, oldrev, newrev)
    else:
        # no common content type (e.g. text/x-moin-wiki vs image/png)
        # we can't render a diff, so we just show a message.
        # we use the new revision's item to render the page structure around the message.
        try:
            item = Item.create(fqname.fullname, rev_id=newrev.revid)
        except AccessDenied:
            abort(403)
        diff_html = (
            Markup('<div class="caution">')
            + _("Cannot generate a comparison view because revisions have different content types.")
            + Markup("<br>")
            + _("Old content type: {old_ct}").format(old_ct=oldrev.meta[CONTENTTYPE])
            + Markup("<br>")
            + _("New content type: {new_ct}").format(new_ct=newrev.meta[CONTENTTYPE])
            + Markup("</div>")
        )

    item_may = get_item_permissions(item.fqname, item)
    return render_template("diff.html", item_name=item.name, fqname=item.fqname, diff_html=diff_html, may=item_may)


def _diff_raw(item, revid1, revid2):
    try:
        oldrev = item[revid1]
        newrev = item[revid2]
    except KeyError:
        # revid is user-supplied; a missing revision returns 404
        abort(404)
    if oldrev.meta[MTIME] > newrev.meta[MTIME]:
        oldrev, newrev = newrev, oldrev
        revid1, revid2 = revid2, revid1
    commonmt = _common_type(oldrev.meta[CONTENTTYPE], newrev.meta[CONTENTTYPE])

    try:
        item = Item.create(item.name, contenttype=commonmt, rev_id=newrev.revid)
    except AccessDenied:
        abort(403)
    return item.content.render_data_diff_raw(oldrev, newrev)


@frontend.route("/+similar_names/<itemname:item_name>")
def similar_names(item_name):
    """
    list similar item names
    """
    try:
        item = Item.create(item_name)
    except AccessDenied:
        abort(403)
    fq_name = split_fqname(item_name)
    item_may = get_item_permissions(fq_name, item)
    start, end, matches = find_matches(fq_name)
    keys = sorted(matches.keys())
    # TODO later we could add titles for the misc ranks:
    # 8 item_name
    # 4 "{0}/...".format(item_name)
    # 3 "{0}...{1}".format(start, end)
    # 1 "{0}...".format(start)
    # 2 "...{1}".format(end)
    fq_names = []
    for wanted_rank in [8, 4, 3, 1, 2]:
        for fqname in keys:
            rank = matches[fqname]
            if rank == wanted_rank:
                fq_names.append(fqname)
    return render_template(
        "link_list_item_panel.html",
        headline=_("Items with similar names to '{item_name}'").format(item_name=shorten_item_id(item_name)),
        item=item,
        item_name=item_name,  # XXX no item
        fqname=split_fqname(item_name),
        fq_names=fq_names,
        may=item_may,
    )


@frontend.route("/+sitemap/<itemname:item_name>")
def sitemap(item_name):
    """
    sitemap view shows item link structure relative to item_name.

    * If there are multiple links to same item, the item is only listed once: as close
       to item_name as possible.
    * Missing items are marked as missing in template rendering.
    * Links to items where current user lacks read authority are generated, but
       suppressed in template rendering.
    """
    fq_name = split_fqname(item_name)
    try:
        item = Item.create(item_name)
    except AccessDenied:
        abort(403)
    if isinstance(item, NonExistent):
        abort(404, item_name)
    item_may = get_item_permissions(item_name, item)

    max_depth, max_items = current_app.cfg.sitemap_max_depth, current_app.cfg.sitemap_max_items
    backrefs_builder = NestedItemListBuilder(max_depth=max_depth, max_items=max_items)
    backrefs, junk, junk2 = backrefs_builder.build([fq_name], backrefs=True)
    del backrefs[0]  # don't show current item name as sole toplevel list item
    sitemap_builder = NestedItemListBuilder(max_depth=max_depth, max_items=max_items)
    sitemap, no_read_auth, missing = sitemap_builder.build([fq_name])
    del sitemap[0]  # don't show current item name as sole toplevel list item
    return render_template(
        "sitemap.html",
        item=item,
        item_name=item_name,
        backrefs=backrefs,
        sitemap=sitemap,
        fqname=fq_name,
        no_read_auth=no_read_auth,
        missing=missing,
        may=item_may,
        sitemap_cut=sitemap_builder.cut,
        backrefs_cut=backrefs_builder.cut,
    )


class NestedItemListBuilder:
    """
    Build the nested list of the items linked from (or to) an item, transitively.

    The walk is limited: items more than max_depth levels below the starting item are not
    listed, and the links of at most max_items items are looked up. Without these limits,
    one request could walk the whole link graph of the wiki (and with backrefs, run an index
    query per item). If a limit was hit, self.cut is True.
    """

    def __init__(self, max_depth=None, max_items=None):
        self.children = set()
        self.no_read_auth = set()
        self.missing = set()
        self.max_depth = max_depth
        self.items_left = max_items
        self.cut = False

    def build(self, fq_names, backrefs=False):
        """
        Return a list of fqnames and lists containing more fqnames that represent a sitemap.

        The link graph is walked breadth-first (level by level), so each item is listed once,
        at its shortest distance from the starting item(s), below the first item of the level
        above that links to it. A depth-first walk would list an item where it happens to
        come across it first, maybe at the depth limit - and its links would then be missing,
        although they are within the limit.
        """
        childs_of = {}  # fq_name -> the fq_names we first came across when looking up its links
        self.children.update(fq_names)
        level = list(fq_names)  # the fq_names <depth> levels below the starting item(s)
        depth = 0
        while level:
            next_level = []
            for fq_name in level:
                if self.max_depth is not None and depth >= self.max_depth:
                    # do not even look up the links of this item, we would not list them anyway
                    self.cut = True
                    break
                if self.items_left is not None:
                    if self.items_left <= 0:
                        self.cut = True
                        break
                    self.items_left -= 1
                childs = self.childs(fq_name, backrefs=backrefs)
                if childs:
                    self.children.update(childs)
                    childs_of[fq_name] = childs
                    next_level.extend(childs)
            level = next_level
            depth += 1

        def nested(fq_names):
            result = []
            for fq_name in fq_names:
                result.append(fq_name)
                if fq_name in childs_of:
                    result.append(nested(childs_of[fq_name]))
            return result

        return nested(fq_names), self.no_read_auth, self.missing

    def childs(self, fq_name, backrefs=False):
        """
        Return a sorted list of fqnames that link-to or are linked-by fq_name)
        """
        try:
            item = flaskg.storage.get_item(**fq_name.query)
            meta = item.item.meta
            # The meta is the current revision's, as indexed on LATEST_REVS.
            mayread = flaskg.storage.may_read_rev(meta, None, LATEST_REVS)
        except (AccessDenied, KeyError):
            return []
        if item.itemid is None:
            self.missing.add(fq_name)
        if not mayread:
            # user lacks read permission to item already added to self.children
            # to save time we handle it later in template rendering
            self.no_read_auth.add(fq_name)
            return []
        if backrefs:
            itemlinks = _backrefs(fq_name.value)
        else:
            itemlinks = set(split_fqname_list(meta.get(ITEMLINKS, []) + meta.get(ITEMTRANSCLUSIONS, [])))
        # test for child not in self.children prevents loops when 2 or more items link to each other
        return sorted([child for child in itemlinks if child not in self.children])


@frontend.route("/+tags", defaults=dict(namespace=NAMESPACE_DEFAULT), methods=["GET"])
@frontend.route("/<namespace>/+tags")
def global_tags(namespace):
    """
    Show a list or tag cloud of tags in this wiki.

    If namespace == 'all' tags from all namespaces are shown.
    If namespace == '' tags from the default namespace are shown.
    If namespace == '<namespace>' tags from that namespace are shown.
    """
    title_name = _("Global Tags")
    if namespace == NAMESPACE_ALL:
        query = Term(HAS_TAG, True)
        fqname = CompositeName(NAMESPACE_ALL, NAME_EXACT, "")
    else:
        query = And([Term(NAMESPACE, namespace), Term(HAS_TAG, True)])
        fqname = split_fqname(namespace)
    if namespace == NAMESPACE_DEFAULT:
        headline = _("Global Tags")
    elif namespace == NAMESPACE_ALL:
        headline = _("Global Tags in All Namespaces")
    else:
        headline = _("Tags in Namespace '{namespace}'").format(namespace=namespace)
    # no sortedby: only the tag counts are used, and sorting by a field without a column walks the whole index
    metas = flaskg.storage.search_meta(query, idx_name=LATEST_REVS, limit=None)
    tags_counts = {}
    for meta in metas:
        tags = meta.get(TAGS, [])
        logger.debug(f"name {meta[NAME]!r} rev {meta[REVID]} tags {tags!r}")
        for tag in tags:
            tags_counts[tag] = tags_counts.setdefault(tag, 0) + 1
    tags_counts = sorted(tags_counts.items())
    if tags_counts:
        # this is a simple linear scaling
        counts = [count for _tags, count in tags_counts]
        count_min = min(counts)
        count_max = max(counts)
        weight_max = 9.99
        if count_min == count_max:
            scale = weight_max / 2
        else:
            scale = weight_max / (count_max - count_min)

        def cls(count):
            # return the css class for this tag
            weight = scale * (count - count_min)
            return f"weight{int(weight)}"  # weight0, ..., weight9

        tags = [(cls(count), tag) for tag, count in tags_counts]
    else:
        tags = []
    return render_template("global_tags.html", headline=headline, title_name=title_name, fqname=fqname, tags=tags)


@frontend.route("/+tags/<itemname:tag>", defaults=dict(namespace=NAMESPACE_DEFAULT), methods=["GET"])
@frontend.route("/<namespace>/+tags/<itemname:tag>")
def tagged_items(tag, namespace):
    """
    show all items' names that have tag <tag> and belong to namespace <namespace>
    """
    query = Term(TAGS, tag)
    if namespace != NAMESPACE_ALL:
        query = And([query, Term(NAMESPACE, namespace)])
    metas = flaskg.storage.search_meta(query, limit=None)
    fq_names = [gen_fqnames(meta) for meta in metas]
    fq_names = [fqn for sublist in fq_names for fqn in sublist]
    return render_template(
        "link_list_no_item_panel.html",
        headline=_("Items tagged with {tag}").format(tag=tag),
        item_name=tag,
        fq_names=fq_names,
    )


@frontend.route("/+template/<path:filename>")
def template(filename):
    """
    Serve a rendered template from <filename>

    used for (but not limited to) translation of javascript / css / html
    """
    try:
        content = render_template(filename)
    except TemplateNotFound:
        # filename is unvalidated caller input, e.g. a browser probing
        # for a nonexistent *.js.map.
        abort(404)
    ct, enc = mimetypes.guess_type(filename)
    response = make_response((content, 200, {"content-type": ct or "text/plain;charset=utf-8"}))
    if ct in ["application/javascript", "text/css", "text/html"]:
        # this is assuming that:
        # * js / css / html templates rarely change (maybe just on sw updates)
        # * we are using templates for these to translate them, translations rarely change
        # * the rendered template output is just specific per user but does not change in time
        #   or by other circumstances
        cache_timeout = 24 * 3600  # 1 day
        is_public = False  # expanded template may be different for each user (translation)
    else:
        # safe defaults:
        cache_timeout = None
        is_public = False
    if cache_timeout is not None:
        # set some cache control headers, so browsers do not request this again and again:
        response.cache_control.public = is_public
        response.cache_control.max_age = cache_timeout
        response.expires = int(time.time() + cache_timeout)
    return response


@frontend.route("/+new", methods=["GET", "POST"])
def new():
    # TODO: Implement creation of blog entries
    raise NotImplementedError


@frontend.after_request
def add_security_headers(resp):
    return add_csp_headers(resp)


@frontend.errorhandler(BadRequest)
def bad_request(error):
    # custom HTML page for HTTP 400
    setattr(flaskg, "no_variable_injection", True)
    return render_template("400.html", msg=error), 400


def internal_error(error):
    # Unhandled exception: log it with an Error ID and render the generic
    # error box. Never leak tracebacks to the client.
    error_id = uuid.uuid4().hex[:12]
    logger.exception("Unhandled exception %s path=%s", error_id, request.path)
    # Compose the description from crash.html's msgids so the existing
    # translations apply; a single new string would be untranslated.
    content = render_template(
        "error.html",
        title=_("Internal error"),
        description=_("An unexpected error occurred.")
        + " "
        + _(
            "More details have been logged. The following data will be helpful for the site admin in locating the corresponding log entries:"
        )
        + " "
        + _("Error ID")
        + " "
        + error_id,
    )
    return content, 500


@frontend.errorhandler(404)
def page_not_found(e):
    if getattr(flaskg, "no_variable_injection", False):
        # Static file requests skip cfg setup, so the themed
        # 404.html would itself crash rendering.
        return e.get_response()
    return render_template("404.html", path=request.path, item_name=e.description), 404
