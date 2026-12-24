# Copyright: 2026 MoinMoin project
# License: GNU GPL v2 (or any later version), see LICENSE.txt for details.

"""
MoinMoin - tests for moin.cli.maint.validate_metadata.
"""

from io import BytesIO

import pytest

from moin import current_app
from moin.cli.maint.validate_metadata import ValidateMetadata
from moin.constants.itemtypes import ITEMTYPE_DEFAULT, ITEMTYPE_USERPROFILE
from moin.constants.keys import ADDRESS, BOOKMARKS, CONTENTTYPE, ITEMTYPE, NAME, PARENTID, REV_NUMBER, REVID, SIZE
from moin.storage import BACKEND_DEFAULT
from moin.storage.backends.stores import Backend
from moin.user import create_user, User


@pytest.fixture
def imported_profile(_req_ctx):
    """
    Return the metadata of a user profile as import19 used to store it, see #2488:
    there is no itemtype, no revision number and no address.
    """
    # sha512_crypt passlib hash for '12345', upgraded to argon2 at login:
    pw_hash = (
        "$6$rounds=1001$y9ObPHKb8cvRCs5G$39IW1i5w6LqXPRi4xqAu3OKv1UO"
        "pVKNkwk7zPnidsKZWqi1CrQBpl2wuq36J/s6yTxjCnmaGzv/2.dAmM8fDY/"
    )
    ret = create_user("JoeDoe", pw_hash, None, validate=False, is_encrypted=True)
    assert ret is None, f"create_user returned: {ret}"
    meta = dict(User(name="JoeDoe").profile._meta)
    for key in (ITEMTYPE, REV_NUMBER, ADDRESS):
        del meta[key]
    return meta


def test_fix_userprofile_without_itemtype(imported_profile):
    current_app.storage.backend.store(imported_profile, BytesIO(b""))
    assert ValidateMetadata("userprofiles", fix=True) == {imported_profile[REVID]}
    assert ValidateMetadata("userprofiles") == set()

    # this login saves the profile, because it upgrades the password hash
    assert User(name="JoeDoe", password="12345").valid

    user = User(name="JoeDoe")
    assert user.enc_password.startswith("$argon2")
    assert user.profile[ITEMTYPE] == ITEMTYPE_USERPROFILE
    assert user.profile[REV_NUMBER] == 1


def test_fix_keeps_existing_metadata(imported_profile):
    imported_profile[ITEMTYPE] = ITEMTYPE_DEFAULT
    imported_profile[ADDRESS] = "192.0.2.1"
    current_app.storage.backend.store(imported_profile, BytesIO(b""))
    # only the revision number is missing
    assert ValidateMetadata("userprofiles", fix=True) == {imported_profile[REVID]}

    profile = User(name="JoeDoe").profile
    assert profile[REV_NUMBER] == 1
    assert profile[ITEMTYPE] == ITEMTYPE_DEFAULT
    assert profile[ADDRESS] == "192.0.2.1"


def test_fix_bookmarks_stored_as_list(imported_profile):
    interwikiname = current_app.cfg.interwikiname
    # import19 used to store the bookmarks like this, see #2482
    imported_profile[BOOKMARKS] = [[interwikiname, 1794693168], ["OtherWiki", 1700000000]]
    current_app.storage.backend.store(imported_profile, BytesIO(b""))
    assert ValidateMetadata("userprofiles", fix=True) == {imported_profile[REVID]}
    assert ValidateMetadata("userprofiles") == set()

    user = User(name="JoeDoe", password="12345")
    assert user.profile[BOOKMARKS] == {interwikiname: 1794693168, "OtherWiki": 1700000000}
    assert user.bookmark == 1794693168


@pytest.mark.parametrize("indexed", [True, False], ids=["indexed", "unindexed"])
def test_fix_keeps_data(_req_ctx, tmp_path, monkeypatch, indexed):
    # the fs store reads and writes the same data file when a revision is overwritten
    backend = Backend.from_uri(f"fs:{tmp_path}/%(kind)s")
    backend.create()
    monkeypatch.setitem(current_app.cfg.backend_mapping, BACKEND_DEFAULT, backend)

    contents = {}
    for rev_number in (1, 2):
        content = bytes(range(256)) * 1024 * rev_number
        meta = {NAME: ["Example"], ITEMTYPE: ITEMTYPE_DEFAULT, CONTENTTYPE: "application/octet-stream"}
        current_app.storage["Example"].store_revision(meta, BytesIO(content))
        revid = meta[REVID]
        contents[revid] = content
        if not indexed:
            current_app.storage.remove_revision(revid, async_=False)
        del meta[ITEMTYPE]
        meta.pop(REV_NUMBER, None)
        meta.pop(PARENTID, None)
        backend.store(meta, BytesIO(content))

    assert ValidateMetadata(BACKEND_DEFAULT, fix=True) == set(contents)
    assert ValidateMetadata(BACKEND_DEFAULT) == set()
    for revid, content in contents.items():
        meta, data = backend.retrieve(revid)
        with data:
            assert data.read() == content
        assert meta[SIZE] == len(content)
        assert meta[ITEMTYPE] == ITEMTYPE_DEFAULT
