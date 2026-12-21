# Copyright: 2016 MoinMoin:RogerHaase
# License: GNU GPL v2 (or any later version), see LICENSE.txt for details.

"""
Helper to get prior, current, and next revisions and modification times.
"""

from flask import abort, request
from whoosh.query import Term
from moin import flaskg
from moin.constants.keys import ALL_REVS, CURRENT, ITEMID, MTIME


def prior_next_revs(revid, itemid):
    """
    If viewing a revision other than the current revision,
    return prior, current, and next revision IDs and timestamps; otherwise return None * 6.
    """
    try:
        show_revision = request.view_args["rev"] != CURRENT
    except KeyError:
        # maintenance scripts, such as dump-html, have request.view_args == {}
        show_revision = False
    if show_revision:
        # Query by itemid, not by the item's current name: a name-based query only
        # matches revisions indexed under that name, but renaming an item does not
        # retroactively update older revisions' indexed NAME. itemid is stable
        # across renames, so this finds the full history either way.
        query = Term(ITEMID, itemid)
        revs = flaskg.storage.search(query, idx_name=ALL_REVS, sortedby=[MTIME], reverse=True, limit=None)
        rev_ids = []
        mtimes = []
        for rev in revs:
            mtimes.append(dict(rev.meta)["mtime"])
            rev_ids.append(rev.revid)
        if revid not in rev_ids:
            # revid is user-supplied; a missing revision returns 404
            abort(404, request.view_args["item_name"])
        prior_rev = next_rev = prior_mtime = next_mtime = None
        current_idx = rev_ids.index(revid)
        current_mtime = mtimes[current_idx]
        if current_idx:
            next_rev = rev_ids[current_idx - 1]
            next_mtime = mtimes[current_idx - 1]
        if current_idx < len(rev_ids) - 1:
            prior_rev = rev_ids[current_idx + 1]
            prior_mtime = mtimes[current_idx + 1]
        return (prior_rev, revid, next_rev, prior_mtime, current_mtime, next_mtime)
    return (None,) * 6
