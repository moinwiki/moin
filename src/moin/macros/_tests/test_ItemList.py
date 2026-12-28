# Copyright: 2022 MoinMoin
# License: GNU GPL v2 (or any later version), see LICENSE.txt for details.

"""
MoinMoin - tests for moin.macros.ItemList.
"""

import pytest

from moin.items import Item
from moin.constants.keys import CONTENTTYPE, ITEMTYPE, REV_NUMBER
from moin._tests import wikiconfig, update_item

meta = {CONTENTTYPE: "text/x.moin.wiki;charset=utf-8", ITEMTYPE: "default", REV_NUMBER: 1}


@pytest.mark.usefixtures("_req_ctx")
class TestItemListMacro:
    """
    Call the ItemList macro and test the output.
    """

    class Config(wikiconfig.Config):
        """
        Provide a fresh app with empty backends for these tests.
        """

    def test_ItemListFullPath(self):
        update_item("item01", meta, "some-content")
        update_item("item02", meta, "some-content")
        update_item("other", meta, "some-content")

        update_item("TestItemList", meta, '<<ItemList(item="",startswith="item",display="FullPath")>>')

        rendered = Item.create("TestItemList").content.render_data()
        assert 'a href="/item01">item01' in rendered
        assert 'a href="/item02">item02' in rendered
        assert "other" not in rendered

    def test_ItemListChildPath(self):
        update_item("item01", meta, "some-content")
        update_item("item02", meta, "some-content")
        update_item("other", meta, "some-content")

        update_item("TestItemList", meta, '<<ItemList(item="",startswith="item",display="ChildPath")>>')

        rendered = Item.create("TestItemList").content.render_data()
        assert 'a href="/item01">item01' in rendered
        assert 'a href="/item02">item02' in rendered
        assert "other" not in rendered

    def test_ItemListParent(self):
        update_item("parent", meta, "some-content")
        update_item("parent/item01", meta, "some-content")
        update_item("parent/item02", meta, "some-content")
        update_item("parent/other01", meta, "some-content")
        update_item("item03", meta, "some-content")
        update_item("other02", meta, "some-content")

        update_item("TestItemList01", meta, '<<ItemList(item="",startswith="parent/item")>>')

        rendered = Item.create("TestItemList01").content.render_data()
        assert 'a href="/parent/item01">parent/item01' in rendered
        assert 'a href="/parent/item02">parent/item02' in rendered
        assert "other" not in rendered

        update_item("TestItemList02", meta, '<<ItemList(item="parent",startswith="item")>>')

        rendered = Item.create("TestItemList02").content.render_data()
        assert "other02" not in rendered
        assert "item03" not in rendered

    def test_ItemListRegex(self):
        update_item("parent", meta, "some-content")
        update_item("parent/item01", meta, "some-content")
        update_item("parent/otheritem", meta, "some-content")
        update_item("item02", meta, "some-content")
        update_item("other02", meta, "some-content")

        update_item("TestItemList03", meta, '<<ItemList(item="",regex="item")>>')

        rendered = Item.create("TestItemList03").content.render_data()
        assert 'a href="/parent/item01">parent/item01' in rendered
        assert 'a href="/parent/otheritem">parent/otheritem' in rendered
        assert 'a href="/item02">item02' in rendered
        assert "other02" not in rendered

        update_item("TestItemList04", meta, '<<ItemList(item="parent",regex="^parent/item")>>')

        rendered = Item.create("TestItemList04").content.render_data()
        assert 'a href="/parent/item01">parent/item01' in rendered
        assert "item02" not in rendered
        assert "other" not in rendered

    @pytest.mark.parametrize(
        "heading,title", [("= Some Title =", "Some Title"), ("= E=mc2 =", "E=mc2"), ("== a == b ==", "a == b")]
    )
    def test_ItemListItemTitle(self, heading, title):
        update_item("item01", meta, f"{heading}\nsome-content")
        update_item("TestItemList05", meta, '<<ItemList(item="",startswith="item",display="ItemTitle")>>')

        rendered = Item.create("TestItemList05").content.render_data()
        assert f'a href="/item01">{title}</a>' in rendered
