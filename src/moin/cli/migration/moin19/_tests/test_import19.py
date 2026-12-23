# Copyright: 2026 MoinMoin project
# License: GNU GPL v2 (or any later version), see LICENSE.txt for details.

"""
MoinMoin - tests for moin.cli.migration.moin19.import19.
"""

from moin.cli.migration.moin19.import19 import UserRevision
from moin.constants.contenttypes import CONTENTTYPE_USER
from moin.constants.itemtypes import ITEMTYPE_USERPROFILE
from moin.constants.keys import BOOKMARKS, CONTENTTYPE, EMAIL, ENC_PASSWORD, ITEMTYPE, NAME, NAMESPACE, REV_NUMBER
from moin.constants.namespaces import NAMESPACE_USERPROFILES


def test_user_revision(tmp_path):
    uid = "1234567890.123.4567"
    pw_hash = (
        "$6$rounds=1001$y9ObPHKb8cvRCs5G$39IW1i5w6LqXPRi4xqAu3OKv1UO"
        "pVKNkwk7zPnidsKZWqi1CrQBpl2wuq36J/s6yTxjCnmaGzv/2.dAmM8fDY/"
    )
    (tmp_path / uid).write_text(
        f"name=JoeDoe\nemail=joe@example.org\nenc_password={{PASSLIB}}{pw_hash}\n"
        "bookmarks{}=MyWiki:1794693168000000\tOtherWiki:1700000000000000\n",
        encoding="utf-8",
    )
    meta = UserRevision(str(tmp_path), uid).meta
    assert meta[NAME] == ["JoeDoe"]
    assert meta[EMAIL] == "joe@example.org"
    assert meta[ENC_PASSWORD] == pw_hash
    assert meta[NAMESPACE] == NAMESPACE_USERPROFILES
    assert meta[CONTENTTYPE] == CONTENTTYPE_USER
    assert meta[ITEMTYPE] == ITEMTYPE_USERPROFILE
    assert meta[REV_NUMBER] == 1
    assert meta[BOOKMARKS] == {"MyWiki": 1794693168, "OtherWiki": 1700000000}
