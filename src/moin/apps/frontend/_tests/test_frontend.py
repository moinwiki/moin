# Copyright: 2010 MoinMoin:ThomasWaldmann
# License: GNU GPL v2 (or any later version), see LICENSE.txt for details.

"""
MoinMoin - Tests for frontend
"""

from __future__ import annotations

from typing import Any, TYPE_CHECKING, Iterable
from io import BytesIO

import json
import os
import sqlite3
import time

import pytest

from flask import url_for
from lxml import etree
from werkzeug.datastructures import FileStorage

from moin import current_app, flaskg, themes, user
from moin.constants.keys import COMMENT, CURRENT, DATAID, HASH_ALGORITHM, MTIME, PARENTID, REV_NUMBER, REVID, SIZE
from moin.apps._tests.utils import (
    create_user,
    login,
    convert_item,
    modify_item,
    make_modify_form_data,
    set_user_in_client_session,
)
from moin.apps.frontend import views
from moin.utils.edit_locking import DB_NAME, SQL

if TYPE_CHECKING:
    from flask.testing import FlaskClient
    from werkzeug.test import TestResponse


def client_request(
    client: FlaskClient, method: str, url: str, *, user: user.User | None = None, **kwargs: Any
) -> TestResponse:
    if user is not None:
        set_user_in_client_session(client, user)
    print(f"client request: {method} {url}")
    return client.open(url, method=method, **kwargs)


@pytest.mark.usefixtures("_req_ctx")
class TestFrontend:

    def _test_view(
        self,
        viewname,
        *,
        status: str = "200 OK",
        data: Iterable[str] = ("<html lang=", "</html>"),
        content_types: Iterable[str] = ("text/html; charset=utf-8",),
        viewargs: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        user: user.User | None = None,
    ) -> TestResponse:

        if viewargs is None:
            viewargs = {}
        if params is None:
            params = {}

        with current_app.test_client() as client:

            request_url = url_for(viewname, **viewargs)

            response = client_request(client, "HEAD", request_url, user=user, data=params)
            assert response.status == status
            assert response.headers["Content-Type"] in content_types

            response = client_request(client, "GET", request_url, user=user, data=params)
            assert response.status == status
            assert response.headers["Content-Type"] in content_types
            rv_data = response.data.decode()
            for item in data:
                assert item in rv_data

            return response

    def _test_view_post(
        self,
        viewname: str,
        *,
        status: str = "302 FOUND",
        content_types: Iterable[str] = ("text/html; charset=utf-8",),
        data: Iterable[str] = ("<html lang=", "</html>"),
        form: dict[str, Any] | None = None,
        viewargs: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        user: user.User | None = None,
    ) -> TestResponse:

        if params is None:
            params = {}
        if viewargs is None:
            viewargs = {}
        if form is None:
            form = {}

        request_url = url_for(viewname, **viewargs)
        print("POST %s" % request_url)

        with current_app.test_client() as client:
            response = client_request(client, "POST", request_url, user=user, query_string=params, data=form)
            assert response.status == status
            assert response.headers["Content-Type"] in content_types
            rv_data = response.get_data(as_text=True)
            for item in data:
                assert item in rv_data
            return response

    def post_xhr_request(
        self,
        viewname: str,
        *,
        status: str = "302 FOUND",
        data: dict[str, Any] | None = None,
        viewargs: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        user: user.User | None = None,
        expected: dict[str, Any] = {},
    ) -> TestResponse:

        if params is None:
            params = {}
        if viewargs is None:
            viewargs = {}

        request_url = url_for(viewname, **viewargs)
        print("POST %s" % request_url)

        with current_app.test_client() as client:
            response = client_request(
                client,
                "POST",
                request_url,
                user=user,
                query_string=params,
                data=json.dumps(data),
                content_type="application/json; charset=utf-8",
            )
            assert response.status == status
            assert response.headers["Content-Type"] == "application/json"
            assert response.is_json
            rv_data = response.json
            assert isinstance(rv_data, dict)
            for key, val in expected.items():
                assert key in rv_data
                assert val == rv_data[key]
            return response

    def test_ajaxdelete_item_name_route(self):
        self.post_xhr_request(
            "frontend.ajaxdelete",
            status="200 OK",
            viewargs=dict(item_name="DoesntExist"),
            data=dict(itemnames=["DoesntExist"], comment="Test"),
            expected={"itemnames": []},
        )

    def test_ajaxdelete_no_item_name_route(self):
        self.post_xhr_request(
            "frontend.ajaxdelete",
            status="200 OK",
            data=dict(itemnames=["DoesntExist"], comment="Test"),
            expected={"itemnames": []},
        )

    def test_ajaxdestroy_item_name_route(self):
        self.post_xhr_request(
            "frontend.ajaxdestroy",
            status="200 OK",
            viewargs=dict(item_name="DoesntExist"),
            data=dict(itemnames=["DoesntExist"], comment="Test"),
            expected={"itemnames": []},
        )

    def test_ajaxdestroy_no_item_name_route(self):
        self.post_xhr_request(
            "frontend.ajaxdestroy",
            status="200 OK",
            data=dict(comment="Test", itemnames=["DoesntExist"]),
            expected={"itemnames": []},
        )

    def test_ajaxdelete_non_json_returns_400(self):
        with current_app.test_client() as client:
            rv = client.post("/+ajaxdelete", data="not json", content_type="text/plain")
            assert rv.status_code == 400

    def test_ajaxdelete_missing_fields_returns_400(self):
        with current_app.test_client() as client:
            rv = client.post("/+ajaxdelete", json={})
            assert rv.status_code == 400
            rv = client.post("/+ajaxdelete", json={"itemnames": ["x"]})
            assert rv.status_code == 400

    def test_ajaxdelete_non_dict_json_returns_400(self):
        with current_app.test_client() as client:
            for bad in ('"foo"', "41", "true"):
                rv = client.post("/+ajaxdelete", data=bad, content_type="application/json")
                assert rv.status_code == 400
            rv = client.post("/+ajaxdelete", json=[])
            assert rv.status_code == 400

    def test_ajaxdelete_non_string_itemnames_returns_400(self):
        with current_app.test_client() as client:
            rv = client.post("/+ajaxdelete", json={"itemnames": ["x", 42, None], "comment": "Test"})
            assert rv.status_code == 400
            rv = client.post("/+ajaxdestroy", json={"itemnames": [42], "comment": "Test"})
            assert rv.status_code == 400

    def test_ajaxmodify(self):
        self._test_view_post("frontend.ajaxmodify", status="404 NOT FOUND", viewargs=dict(item_name="DoesntExist"))

    def test_ajaxsearch_escapes_html_in_tags(self, client):
        create_user("moin", "Xiwejr622")
        login(client, "moin", "Xiwejr622")
        payload = "<img src=x onerror=alert(document.domain)>"

        modify_item(
            client, "XssTagItem", make_modify_form_data("XssTagItem", content="searchmarker", meta_form_tags=payload)
        )

        response = client.get(url_for("frontend.search"), query_string={"q": "searchmarker"})
        html = response.get_data(as_text=True)

        assert response.status_code == 200
        # The tag must be HTML-escaped, not interpreted as markup.
        assert "&lt;img src=x onerror=alert(document.domain)&gt;" in html
        assert payload not in html

    def test_meta_escapes_html_in_item_name(self, client):
        create_user("moin", "Xiwejr622")
        login(client, "moin", "Xiwejr622")
        item_name = "<img src=x onerror=alert(document.domain)>"

        modify_item(client, item_name, make_modify_form_data(item_name, content="Test item"))

        response = client.get(url_for("frontend.show_item_meta", item_name=item_name))
        html = response.get_data(as_text=True)

        assert response.status_code == 200
        # The HTML in itemname must be escaped.
        assert "&lt;img src=x onerror=alert(document.domain)&gt;" in html
        assert item_name not in html

        # Rename the item to test name_old
        new_name = "RenamedXssItem"

        response = client.post(
            url_for("frontend.rename_item", item_name=item_name), data={"target": new_name}, follow_redirects=True
        )
        assert response.status_code == 200

        response = client.get(url_for("frontend.show_item_meta", item_name=new_name))
        html = response.get_data(as_text=True)

        assert response.status_code == 200
        # The old item name must also be escaped
        assert "&lt;img src=x onerror=alert(document.domain)&gt;" in html
        assert item_name not in html

    def test_meta_escapes_external_links(self, client):
        create_user("moin", "Xiwejr622")
        login(client, "moin", "Xiwejr622")
        item_name = "ExtLinkItem"
        modify_item(client, item_name, make_modify_form_data(item_name, content="[[http://example.org/'x&y=1]]"))

        response = client.get(url_for("frontend.show_item_meta", item_name=item_name))
        html = response.get_data(as_text=True)

        assert response.status_code == 200
        # The external link must be escaped in the href attribute, too.
        assert 'href="http://example.org/&#39;x&amp;y=1"' in html

    def test_css_escapes_html_in_style(self, client, monkeypatch):
        # A malicious CSS definition must not be able to terminate the style element and inject executable HTML
        payload = (
            "color: red; }</style>" "<img src=x onerror=alert(document.domain)>" "<style> .injected { color: blue;"
        )

        # Inject css_classes into a normal frontend template render using base.html and its css_escape filter
        original_render_template = views.render_template

        def render_template_with_css(template_name, **context):
            context["css_classes"] = {"xss-test": payload}
            return original_render_template(template_name, **context)

        monkeypatch.setattr(views, "render_template", render_template_with_css)

        response = client.get(url_for("frontend.search"))
        html = response.get_data(as_text=True)

        assert response.status_code == 200

        # Normal CSS declarations must remain unchanged.
        assert ".xss-test { color: red;" in html

        # HTML-sensitive characters must be CSS-escaped.
        assert r"\00003c/style\00003e" in html
        assert r"\00003cimg" in html

        # The injected HTML must not appear as actual markup.
        assert "</style><img" not in html
        assert "<img src=x onerror=" not in html

        # The original malicious payload must not appear unescaped.
        assert payload not in html

    def test_jfu_server(self):
        self._test_view_post(
            "frontend.jfu_server",
            status="200 OK",
            content_types=["application/json"],
            data=["{", "}"],
            form=dict(
                file_storage=FileStorage(
                    BytesIO(b"Hello, world"),
                    filename="C:\\fakepath\\DoesntExist.txt",
                    content_type="text/plain; charset=utf-8",
                )
            ),
            viewargs=dict(item_name="WillBeCreated"),
        )

    def test_show_item(self):
        self._test_view("frontend.show_item", status="404 NOT FOUND", viewargs=dict(item_name="DoesntExist"))

    def test_show_dom(self):
        self._test_view(
            "frontend.show_dom",
            status="404 NOT FOUND",
            data=["<?xml", ">"],
            viewargs=dict(item_name="DoesntExist"),
            content_types=["text/xml; charset=utf-8"],
        )

    def test_indexable(self):
        self._test_view("frontend.indexable", status="404 NOT FOUND", viewargs=dict(item_name="DoesntExist"))

    def test_highlight_item(self):
        self._test_view("frontend.highlight_item", status="404 NOT FOUND", viewargs=dict(item_name="DoesntExist"))

    def test_show_item_meta(self):
        self._test_view("frontend.show_item_meta", status="404 NOT FOUND", viewargs=dict(item_name="DoesntExist"))

    def test_content_item(self):
        self._test_view("frontend.content_item", status="404 NOT FOUND", viewargs=dict(item_name="DoesntExist"))

    def test_get_item(self):
        self._test_view("frontend.get_item", status="404 NOT FOUND", viewargs=dict(item_name="DoesntExist"))

    def test_download_item(self):
        self._test_view("frontend.download_item", status="404 NOT FOUND", viewargs=dict(item_name="DoesntExist"))

    @pytest.mark.parametrize(
        "mimetype", ["text/html", "text/html; foo", "text/html; charset=", "\r\nX-Injected: 1", "text/☃"]
    )
    def test_download_item_crafted_mimetype(self, mimetype):
        # A crafted ?mimetype= must render with the stored content type,
        # never a 500 (CR/LF -> Werkzeug ValueError) or a response real
        # WSGI servers cannot encode as latin-1 (non-ASCII, controls).
        from moin._tests import update_item

        update_item("DlItem", {"contenttype": "text/plain;charset=utf-8"}, b"hello")
        with current_app.test_client() as client:
            rv = client.get(url_for("frontend.download_item", item_name="DlItem"), query_string={"mimetype": mimetype})
            assert rv.status_code == 200
            ct = rv.headers["Content-Type"]
            assert "\r" not in ct and "\n" not in ct and "X-Injected" not in rv.headers
            ct.encode("latin-1")

    def test_convert_item(self):
        self._test_view(
            "frontend.convert_item",
            status="404 NOT FOUND",
            viewargs=dict(item_name="DoesntExist"),
            params=dict(contenttype="text/plain"),
        )

    def test_modify_item(self):
        self._test_view("frontend.modify_item", status="200 OK", viewargs=dict(item_name="DoesntExist"))

    @pytest.mark.parametrize(
        "png_data,filepath",
        [
            # garbage that used to decode silently (urlsafe_b64decode
            # discards invalid chars) must now 400, not store garbage
            ("data:image/png;base64,A!B@C#D", "!!!!"),
            # missing comma is no longer accepted as raw base64
            ("A!B@C#D", "!!!!"),
            # invalid base64 padding
            ("data:image/png;base64,aGVsbG8", "!!!!"),
            # non-ASCII payload
            ("data:image/png;base64,aGVsbG收入8=", "!!!!"),
            # empty payloads
            ("", ""),
        ],
    )
    def test_modify_svgdraw_crafted_post(self, client, png_data, filepath):
        # Crafted svgdraw POSTs must 400 on malformed base64, never 500
        # on decode errors and never store silently-decoded garbage.
        # The applet posts to /+modify/<item> with contenttype in the
        # query string (multipart form carries only the drawing fields),
        # and template= (empty) to skip the template picker.
        create_user("drawuser", "Drawpass123")
        login(client, "drawuser", "Drawpass123")
        rv = client.post(
            url_for(
                "frontend.modify_item",
                item_name="DrawItem",
                itemtype="default",
                contenttype="application/x-svgdraw",
                template="",
            ),
            data={"png_data": png_data, "filepath": filepath},
        )
        assert rv.status_code == 400

    def test_modify_svgdraw_valid_post_saves_drawing(self, client):
        # Control: a well-formed data URL must still post cleanly (302)
        # and store the real decoded bytes.
        import base64

        from moin.items import Item

        create_user("drawuser", "Drawpass123")
        login(client, "drawuser", "Drawpass123")
        rv = client.post(
            url_for(
                "frontend.modify_item",
                item_name="DrawItem",
                itemtype="default",
                contenttype="application/x-svgdraw",
                template="",
            ),
            data={"png_data": "data:image/png;base64,aGVsbG8=", "filepath": "PHN2Zy8+"},
        )
        assert rv.status_code == 302
        item = Item.create("DrawItem")
        assert item.content.get_member("drawing.png").read() == base64.urlsafe_b64decode("aGVsbG8=")
        assert item.content.get_member("drawing.svg").read() == base64.urlsafe_b64decode("PHN2Zy8+")

    @pytest.mark.parametrize("theme_name", ["topside", "focus", "basic"])
    def test_modify_item_cancel_preserves_changed_state(self, monkeypatch, theme_name):
        monkeypatch.setattr(current_app.cfg, "theme_default", theme_name)
        with current_app.test_client() as client:
            response = client.get(
                url_for("frontend.modify_item", item_name="DoesntExist"),
                query_string={"itemtype": "default", "contenttype": "text/x.moin.wiki;charset=utf-8"},
                follow_redirects=True,
            )
        assert response.status == "200 OK"
        document = etree.HTML(response.data)
        cancel_buttons = document.xpath('//*[@id="moin-cancel-text-button"]')
        assert len(cancel_buttons) == 1
        assert "onclick" not in cancel_buttons[0].attrib
        if theme_name == "topside":
            proxy_buttons = document.xpath("//button[contains(@class, 'moin-button')]")
            assert len(proxy_buttons) == 3

    def test_modify_item_show_preview(self):

        create_user("björn", "Xiwejr622")
        test_user = flaskg.user = user.User(name="björn", password="Xiwejr622")

        content = "New item content."

        self._test_view_post(
            "frontend.modify_item",
            status="200 OK",
            viewargs=dict(item_name="quokka"),
            params={"itemtype": "default", "contenttype": "text/x.moin.wiki;charset=utf-8", "template": ""},
            form=make_modify_form_data("quokka", content=content, preview="Preview"),
            user=test_user,
        )

    def test_rename_item(self):
        self._test_view("frontend.rename_item", status="404 NOT FOUND", viewargs=dict(item_name="DoesntExist"))

    def test_delete_item(self):
        self._test_view("frontend.delete_item", status="404 NOT FOUND", viewargs=dict(item_name="DoesntExist"))

    @pytest.mark.parametrize(
        "selected_names",
        [
            # malformed python is a SyntaxError in literal_eval
            "not valid python [",
            # valid literals of the wrong shape must also 400
            "123",
            "{'a': 1}",
            "['a', 1]",
            # deep unary-minus chain exhausts the parser (MemoryError/RecursionError)
            "-" * 100000 + "1",
        ],
    )
    def test_index_submit_deletion_malformed_names_returns_400(self, client, selected_names):
        # Crafted selected-names must 400, never 500 on literal_eval errors.
        rv = client.post(
            url_for("frontend.index", item_name="", action="submit-deletion"), data={"selected-names": selected_names}
        )
        assert rv.status_code == 400

    def test_index_submit_deletion_missing_names_returns_400(self, client):
        # A missing selected-names field must 400, never 500 on literal_eval(None).
        rv = client.post(url_for("frontend.index", item_name="", action="submit-deletion"), data={})
        assert rv.status_code == 400

    def test_index_submit_deletion_valid_names_redirects(self, client):
        # Control: a well-formed list of names still processes (302 redirect).
        rv = client.post(
            url_for("frontend.index", item_name="", action="submit-deletion"), data={"selected-names": "['NoSuchItem']"}
        )
        assert rv.status_code == 302

    def test_index(self):
        self._test_view("frontend.index", status="200 OK", viewargs=dict(item_name="DoesntExist"))

    def test_jfu_server_missing_file_storage_returns_200(self, client):
        # A POST without the file_storage field must report the failure
        # as JSON, never 500 on file_storage.close() in the finally block.
        rv = client.post(url_for("frontend.jfu_server", item_name=""), data={})
        assert rv.status_code == 200
        assert rv.get_json()["css_class"] == "jfu-failed"

    def test_forwardrefs(self):
        self._test_view("frontend.forwardrefs", status="200 OK", viewargs=dict(item_name="DoesntExist"))

    def test_backrefs(self):
        self._test_view("frontend.backrefs", status="200 OK", viewargs=dict(item_name="DoesntExist"))

    def test_history(self):
        self._test_view("frontend.history", status="404 NOT FOUND", viewargs=dict(item_name="DoesntExist"))

    def test_diff(self):
        # TODO: Add another test with valid rev1 and rev2 URL args and an existing item.
        self._test_view("frontend.diff", status="404 NOT FOUND", viewargs=dict(item_name="DoesntExist"))

    def test_similar_names(self):
        self._test_view("frontend.similar_names", viewargs=dict(item_name="DoesntExist"))

    def test_sitemap(self):
        self._test_view("frontend.sitemap", status="404 NOT FOUND", viewargs=dict(item_name="DoesntExist"))

    def test_tagged_items(self):
        self._test_view("frontend.tagged_items", status="200 OK", viewargs=dict(tag="DoesntExist"))

    def test_root(self):
        self._test_view("frontend.index")

    def test_robots(self):
        self._test_view("frontend.robots", data=["Disallow:"], content_types=["text/plain; charset=utf-8"])

    def test_search(self):
        self._test_view("frontend.search")

    def test_internal_error_renders_error_box(self):
        # The 500 handler must render the error box with an Error ID,
        # never leak a traceback, and say the ID is for the site admin,
        # since a bare ID means nothing to a visitor.
        from flask import request as flask_request
        from werkzeug.exceptions import InternalServerError

        flask_request.view_args = flask_request.view_args or {}
        content, status = views.internal_error(InternalServerError())
        assert status == 500
        assert "Error ID" in content
        assert "site admin" in content
        assert "Traceback" not in content

    def test_unhandled_exception_renders_logged_500(self, client, monkeypatch):
        # An unhandled view exception must render the generic error box
        # with an Error ID (500), not propagate and not leak a traceback.
        def boom(*args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(views, "url_for_item", boom)
        monkeypatch.setitem(current_app.config, "TESTING", False)
        rv = client.get("/")
        assert rv.status_code == 500
        assert "Error ID" in rv.text
        assert "Traceback" not in rv.text

    def test_revert_item(self):
        self._test_view(
            "frontend.revert_item", status="404 NOT FOUND", viewargs=dict(item_name="DoesntExist", rev="000000")
        )

    def test_mychanges(self):
        self._test_view("frontend.mychanges", viewargs=dict(userid="000000"))

    def test_mychanges_non_numeric_page_num_returns_200(self):
        # page_num is user-supplied; a non-numeric value must fall back to
        # the default rather than raising ValueError as a 500.
        with current_app.test_client() as client:
            rv = client.get("/+mychanges?page_num=abc")
            assert rv.status_code == 200

    def test_global_history_non_numeric_page_num_returns_200(self):
        with current_app.test_client() as client:
            rv = client.get("/+history?page_num=abc")
            assert rv.status_code == 200

    def test_global_history(self):
        self._test_view("frontend.global_history")

    @pytest.mark.parametrize(
        "bookmark",
        [
            "99999999999999999999",
            "-99999999999999999999",
            # in time_t range but past year 9999: datetime raises ValueError
            "253402300800",
            # negative past year 1: datetime raises ValueError
            "-100000000000",
        ],
    )
    def test_history_huge_bookmark_returns_200(self, client, bookmark):
        # A bookmark no datetime can represent must not 500 in utcfromtimestamp.
        create_user("bmuser", "Bmpass123")
        login(client, "bmuser", "Bmpass123")
        modify_item(client, "BmItem", make_modify_form_data("BmItem", content="bm"))
        rv = client.get(f"/+history/BmItem?bookmark={bookmark}")
        assert rv.status_code == 200

    def test_history_valid_bookmark_returns_200(self, client):
        # Control: an ordinary bookmark still filters (200).
        create_user("bmuser", "Bmpass123")
        login(client, "bmuser", "Bmpass123")
        modify_item(client, "BmItem", make_modify_form_data("BmItem", content="bm"))
        rv = client.get("/+history/BmItem?bookmark=1")
        assert rv.status_code == 200

    @pytest.mark.parametrize("stored", ["99999999999999999999", "253402300800"])
    def test_global_history_huge_profile_bookmark_returns_200(self, client, stored):
        # A huge stored bookmark (settable via /+bookmark) must not 500
        # every global history view until cleared.
        create_user("bmuser", "Bmpass123")
        login(client, "bmuser", "Bmpass123")
        rv = client.get(f"/+bookmark?time={stored}")
        assert rv.status_code == 302
        rv = client.get("/+history")
        assert rv.status_code == 200

    def test_wanted_items(self):
        self._test_view("frontend.wanted_items")

    def test_orphaned_items(self):
        self._test_view("frontend.orphaned_items")

    def test_quicklink_item(self):
        self._test_view(
            "frontend.quicklink_item",
            status="302 FOUND",
            viewargs=dict(item_name="DoesntExist"),
            data=["<!doctype html"],
        )

    def test_subscribe_item(self):
        self._test_view("frontend.subscribe_item", status="404 NOT FOUND", viewargs=dict(item_name="DoesntExist"))

    def test_register(self):
        self._test_view("frontend.register")

    def test_verifyemail(self):
        self._test_view("frontend.verifyemail", status="302 FOUND", data=["<!doctype html"])

    def test_verifyemail_invalid_token_no_crash(self):
        # A valid username with a token that was never issued must render
        # "invalid" (redirect) rather than letting the missing
        # RECOVERPASS_KEY / EMAIL_UNVALIDATED profile entries raise
        # KeyError (500). The keys are absent when the wiki config uses
        # minimal user_defaults without the stock recovery entries.
        from moin.constants.keys import EMAIL_UNVALIDATED, RECOVERPASS_KEY

        create_user("verifyuser", "SomePassword123")
        defaults = current_app.cfg.user_defaults
        saved = {k: defaults.pop(k) for k in (RECOVERPASS_KEY, EMAIL_UNVALIDATED) if k in defaults}
        try:
            with current_app.test_client() as client:
                resp = client.get("/+verifyemail?username=verifyuser&token=bogus-token")
                assert resp.status_code == 302
        finally:
            defaults.update(saved)

    def test_lostpass(self):
        self._test_view("frontend.lostpass")

    def test_recoverpass(self):
        self._test_view("frontend.recoverpass")

    def test_login(self):
        self._test_view("frontend.login")

    def test_login_post(self):
        username = "moin"
        password = "Xiwejr622"
        create_user(username, password)
        # same-origin target derived from the wiki's own URL, matching the
        # interwiki_map["Self"] base the test app is configured with
        nexturl = current_app.cfg.interwiki_map["Self"] + "Home"
        response = self._test_view_post(
            "frontend.login",
            form={
                "login_username": username,
                "login_password": password,
                "login_nexturl": nexturl,
                "login_submit": "1",
            },
            data=("Redirecting...",),
        )
        assert response.location == nexturl

    def test_login_post_open_redirect_blocked(self):
        # A crafted nexturl pointing off-site must not redirect the freshly
        # authenticated user away from the wiki; it falls back to the root.
        username = "moin"
        password = "Xiwejr622"
        create_user(username, password)
        response = self._test_view_post(
            "frontend.login",
            form={
                "login_username": username,
                "login_password": password,
                "login_nexturl": "https://evil.example/phish",
                "login_submit": "1",
            },
            data=("Redirecting...",),
        )
        # The fallback redirect is root-relative (e.g. "/"), never an
        # absolute URL, so an off-site host cannot appear in it.
        assert not response.location.startswith("http")
        assert "evil.example" not in response.location
        assert "/+" not in response.location

    def test_logout(self):
        self._test_view("frontend.logout", status="302 FOUND", data=["<!doctype html"])

    def test_usersettings_notloggedin(self):
        # If an anonymous user visits the usersettings view, they will be redirected to the login view.
        self._test_view("frontend.usersettings", status="302 FOUND", data=["<!doctype html"])

    # TODO: Implement test_usersettings_loggedin().

    def test_bookmark(self):
        self._test_view("frontend.bookmark", status="302 FOUND", data=["<!doctype html"])

    def test_diffraw(self):
        # TODO: Add another test with valid rev1 and rev2 URL args and an existing item.
        self._test_view("frontend.diffraw", status="404 NOT FOUND", data=[], viewargs=dict(item_name="DoesntExist"))

    def test_global_tags(self):
        self._test_view("frontend.global_tags")


class TestFrontendNew:

    def test_modify_item_show_preview(self, client):

        create_user("björn", "Xiwejr622")
        login(client, "björn", "Xiwejr622")
        preview_dir = os.path.join(current_app.cfg.instance_dir, "preview")
        start_time = time.time() - 1  # some filesystems have only 1s mtime resolution
        modify_item(
            client,
            "quokka",
            make_modify_form_data("quokka", content="New item content.", preview="Preview"),
            expected_status_code=200,
        )
        # the preview draft file name must not contain the non-ASCII user name, see #1986
        new_drafts = {
            name for name in os.listdir(preview_dir) if os.path.getmtime(os.path.join(preview_dir, name)) >= start_time
        }
        assert new_drafts
        assert all(name.isascii() for name in new_drafts), new_drafts

    def test_convert_item_to_markdown(self, client):
        create_user("björn", "Xiwejr622")
        login(client, "björn", "Xiwejr622")
        modify_item(client, "test1", make_modify_form_data("test1", content="moin test."))
        convert_item(
            client,
            "test1",
            # form data for for template "convert.html"
            {"new_type": "text/x-markdown;charset=utf-8", "comment": "test"},
        )


@pytest.fixture
def custom_setup():
    saved_user = flaskg.user
    flaskg.user = user.User()
    yield
    flaskg.user = saved_user


@pytest.mark.usefixtures("_req_ctx", "custom_setup")
class TestUsersettings:
    reinit_storage = True  # Avoid username/email collisions.

    def test_user_password_change(self):
        create_user("moin", "Xiwejr622")
        flaskg.user = user.User(name="moin", password="Xiwejr622")
        form = self.fillPasswordChangeForm("Xiwejr622", "Woodoo645", "Woodoo645")
        valid = form.validate()
        assert valid  # form data is valid

    def test_user_unicode_password_change(self):
        name = "moin"
        password = "__שם משתמש לא קיים__"  # Hebrew

        create_user(name, password)
        flaskg.user = user.User(name=name, password=password)
        form = self.fillPasswordChangeForm(password, "Woodoo645", "Woodoo645")
        valid = form.validate()
        assert valid  # form data is valid

    def test_user_password_change_to_unicode_pw(self):
        name = "moin"
        password = "Xiwejr622"
        new_password = "__שם משתמש לא קיים__"  # Hebrew

        create_user(name, password)
        flaskg.user = user.User(name=name, password=password)
        form = self.fillPasswordChangeForm(password, new_password, new_password)
        valid = form.validate()
        assert valid  # form data is valid

    def test_fail_user_password_change_pw_mismatch(self):
        create_user("moin", "Xiwejr622")
        flaskg.user = user.User(name="moin", password="Xiwejr622")
        form = self.fillPasswordChangeForm("Xiwejr622", "Piped33", "Woodoo645")
        valid = form.validate()
        # form data is invalid because password1 != password2
        assert not valid

    def test_fail_password_change(self):
        create_user("moin", "Xiwejr622")
        flaskg.user = user.User(name="moin", password="Xiwejr622")
        form = self.fillPasswordChangeForm("Xinetd33", "Woodoo645", "Woodoo645")
        valid = form.validate()
        # form data is invalid because password_current != user.password
        assert not valid

    # Helpers ---------------------------------------------------------

    def fillPasswordChangeForm(self, current_password, password1, password2):
        """helper to fill UserSettingsPasswordForm form"""
        FormClass = views.UserSettingsPasswordForm
        request_form = (
            ("password_current", current_password),
            ("password1", password1),
            ("password2", password2),
            ("submit", "Save"),
        )
        form = FormClass.from_flat(request_form)
        return form


def test_cspreport_get_does_not_crash(client):
    """
    Regression test: before_wiki()/teardown_wiki() skip environment setup
    for /+cspreport/log unconditionally, since only the dedicated
    cspreport() view is meant to handle that path. Previously that view
    was registered POST-only, so the path itself wasn't special to
    Werkzeug's routing -- a GET fell through to the generic show_item
    catch-all instead, which does need flaskg.storage, and crashed with
    AttributeError: storage since setup was skipped for it too.
    cspreport() is now registered for all methods and rejects non-POST
    itself with 405, so it -- not show_item -- is always the one handling
    this path, regardless of method.
    """
    rv = client.get(url_for("frontend.cspreport"))
    assert rv.status_code == 405

    # the real (POST) CSP report path must still work
    rv = client.post(
        url_for("frontend.cspreport"),
        data=json.dumps({"csp-report": {"document-uri": "http://localhost/"}}),
        content_type="application/csp-report",
    )
    assert rv.status_code == 204


def test_cspreport_malformed_body_does_not_crash(client):
    # A valid-JSON body missing the "csp-report" key, or a non-UTF-8 body,
    # must not crash the handler with an unhandled KeyError /
    # UnicodeDecodeError; both are caught and logged, returning 204.
    rv = client.post(
        url_for("frontend.cspreport"), data=json.dumps({"not-csp-report": "x"}), content_type="application/csp-report"
    )
    assert rv.status_code == 204

    rv = client.post(url_for("frontend.cspreport"), data=b"\xff\xfe\x00invalid", content_type="application/csp-report")
    assert rv.status_code == 204


def test_template_missing_file_returns_404(client):
    """
    Regression test: /+template/<filename> passed its filename straight
    to render_template() with no handling for a template that doesn't
    exist, crashing with an unhandled TemplateNotFound -- e.g. a browser
    speculatively probing for a nonexistent *.js.map next to a served
    .js file. Fixing that exposed a second bug: static file requests
    (which /+template/ is one of) skip the before_wiki() setup that
    injects cfg into the template context, so page_not_found()'s themed
    404.html crashed too (UndefinedError: 'cfg' is undefined) trying to
    render the error page itself.
    """
    rv = client.get(url_for("frontend.template", filename="does-not-exist.js.map"))
    assert rv.status_code == 404

    # a real template must still work
    rv = client.get(url_for("frontend.template", filename="dictionary.js"))
    assert rv.status_code == 200


def test_normal_item_404_is_still_themed(client):
    """
    page_not_found()'s plain-response fallback is scoped to
    static file requests only -- an ordinary missing item must still
    get the normal themed 404 page.
    """
    rv = client.get(url_for("frontend.show_item", item_name="DoesNotExist"))
    assert rv.status_code == 404
    assert b"moin-header" in rv.data


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/+serve/does-not-exist/file.css"),  # serve blueprint is GET-only
        ("get", "/_themes/923f4c803ba5"),  # bare hash matches no theme route
        ("post", "/static/js/common.js"),  # flask static route is GET-only
    ],
)
def test_static_prefix_fallthrough_to_show_item_does_not_crash(app, method, path):
    """
    Static-prefixed requests that no static route serves fall through to
    show_item and must get a themed 404, not a 500.

    Each case runs in a fresh app context: the client fixture shares one
    context across requests, so flaskg left over from an earlier request
    could mask a missing setup here.
    """
    with app.app_context(), app.test_client() as client:
        rv = client.open(path, method=method)
        assert rv.status_code == 404
        assert b"moin-header" in rv.data


class TestStaticRequestsSkipWikiSetup:
    """
    Genuine static requests skip the before_wiki() setup, and missing
    files on static routes still get the plain 404. A fresh app context
    per case makes "storage" not in flaskg a real check that the setup
    was skipped.
    """

    @pytest.fixture(scope="class")
    @classmethod
    def cfg(cls):
        from moin._tests import wikiconfig

        static_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(views.__file__))), "static")

        class Config(wikiconfig.Config):
            serve_files = {"static": static_dir}

        return Config

    @pytest.mark.parametrize(
        ("path", "status"),
        [
            ("/static/js/common.js", 200),
            ("/static/does-not-exist.js", 404),
            ("/+serve/static/js/common.js", 200),
            ("/+serve/static/does-not-exist.js", 404),
            ("/+template/dictionary.js", 200),
            ("/+template/does-not-exist.js", 404),
            ("/_themes/topside/css/theme.css", 200),
            ("/_themes/topside/css/does-not-exist.css", 404),
        ],
    )
    def test_static_request_skips_wiki_setup(self, app, path, status):
        with app.app_context(), app.test_client() as client:
            rv = client.get(path)
            assert rv.status_code == status
            assert "storage" not in flaskg
            if status == 404:
                # missing file on a static route: plain 404, no themed page
                assert b"moin-header" not in rv.data


@pytest.mark.parametrize("theme_name", ["topside", "focus"])
@pytest.mark.parametrize(
    ("view_name", "special_view_title"),
    [
        ("frontend.global_history", "Global History"),
        ("frontend.index", "Global Index"),
        ("frontend.global_tags", "Global Tags"),
    ],
)
def test_special_view_title_is_not_appended_to_page_trail(
    client, monkeypatch, theme_name, view_name, special_view_title
):
    """Utility-view titles do not become an extra entry in the item trail."""
    theme = current_app.theme_manager.themes[theme_name]
    monkeypatch.setattr(themes, "get_current_theme", lambda: theme)
    with client.session_transaction() as session:
        session["trail"] = [("MoinTest/Home", [])]

    rv = client.get(url_for(view_name))
    assert rv.status_code == 200

    html = rv.get_data(as_text=True)
    marker = '<div class="moin-breadcrumb">' if theme_name == "focus" else '<ul class="moin-breadcrumb">'
    end_marker = "<!-- Breadcrumb - End -->" if theme_name == "focus" else "</ul>"
    start = html.index(marker)
    end = html.index(end_marker, start)
    breadcrumb = html[start:end]

    assert 'href="/Home"' in breadcrumb
    assert special_view_title not in breadcrumb


def test_show_old_revision_of_renamed_item(client):
    """
    Regression test: prior_next_revs() used to query the search index by the
    item's current name to build the revision list it then searches for the
    requested revid. A rename does not retroactively update older revisions'
    indexed NAME, so a name-based query only finds revisions from after the
    rename -- and viewing an older revision by its revid (e.g. from a link
    or bookmark made before the rename) raised an unhandled
    ValueError: '<revid>' is not in list.
    """
    create_user("moin", "Xiwejr622")
    login(client, "moin", "Xiwejr622")

    old_name = "OldRevNavName"
    new_name = "NewRevNavName"

    modify_item(client, old_name, make_modify_form_data(old_name, comment="first revision"))
    old_revid = flaskg.storage[old_name][CURRENT].meta[REVID]

    modify_item(client, old_name, make_modify_form_data(old_name, comment="before rename"))
    client.post(url_for("frontend.rename_item", item_name=old_name), data={"target": new_name, "comment": "renamed"})

    rv = client.get(url_for("frontend.show_item", item_name=new_name, rev=old_revid))
    assert rv.status_code == 200


def test_nonexistent_revid_returns_404(client):
    """
    Regression test: prior_next_revs() looked up the user-supplied revid in the
    item's revisions without checking that it is there, turning a request for a
    nonexistent revision into an unhandled 500.
    """
    create_user("moin", "Xiwejr622")
    login(client, "moin", "Xiwejr622")

    item_name = "NonexistentRevItem"
    modify_item(client, item_name, make_modify_form_data(item_name, content="hello\n", comment="revision"))

    for view in ("frontend.show_item", "frontend.highlight_item", "frontend.show_item_meta"):
        rv = client.get(url_for(view, item_name=item_name, rev="does-not-exist"))
        assert rv.status_code == 404
        assert f"The item '{item_name}' does not exist" in rv.text


def test_diff_includes_revisions_from_before_a_rename(client):
    """
    Regression test: diff() built its ALL_REVS query from fqname.query, i.e.
    the item's current name. A rename does not retroactively update older
    revisions' indexed NAME, so a name-based query -- the normal case, since
    that's what every link to this page uses -- only matched revisions from
    after the rename. rev_ids then never contained a pre-rename revid, so
    requesting a diff against one silently fell through to a different,
    unrequested revision instead of erroring or honoring the request.
    """
    create_user("moin", "Xiwejr622")
    login(client, "moin", "Xiwejr622")

    old_name = "OldDiffName"
    new_name = "NewDiffName"

    modify_item(client, old_name, make_modify_form_data(old_name, content="AAA\n", comment="first revision"))
    old_revid = flaskg.storage[old_name][CURRENT].meta[REVID]

    modify_item(client, old_name, make_modify_form_data(old_name, content="BBB\n", comment="before rename"))
    client.post(url_for("frontend.rename_item", item_name=old_name), data={"target": new_name, "comment": "renamed"})
    modify_item(client, new_name, make_modify_form_data(new_name, content="CCC\n", comment="after rename"))
    new_revid = flaskg.storage[new_name][CURRENT].meta[REVID]

    rv = client.get(url_for("frontend.diff", item_name=new_name, rev1=old_revid, rev2=new_revid))
    assert rv.status_code == 200
    # the pre-rename revision actually requested must be the one diffed
    # against, not a different one silently substituted for it
    assert b"AAA" in rv.data


def test_diff_offers_no_links_to_other_diffs(client):
    """
    The diff view lets the user move both panes independently. Offered as links,
    that navigation lets a crawler reach every (rev1, rev2) pair of an item, which
    is n*(n-1)/2 urls for n revisions. It must be offered as forms instead.
    """
    create_user("moin", "Xiwejr622")
    login(client, "moin", "Xiwejr622")

    item_name = "DiffNavItem"
    revids = []
    for content in ("AAA\n", "BBB\n", "CCC\n", "DDD\n", "EEE\n"):
        modify_item(client, item_name, make_modify_form_data(item_name, content=content, comment=content))
        revids.append(flaskg.storage[item_name][CURRENT].meta[REVID])

    # a pair in the middle of the history, so every navigation direction applies
    rv = client.get(url_for("frontend.diff", item_name=item_name, rev1=revids[1], rev2=revids[3]))
    assert rv.status_code == 200
    html = rv.data.decode()
    diff_url = url_for("frontend.diff", item_name=item_name)
    assert f'href="{diff_url}' not in html
    tree = etree.HTML(html)
    forms = tree.xpath('//form[@class="moin-diff-nav"]')
    pairs = {
        (form.xpath('.//input[@name="rev1"]/@value')[0], form.xpath('.//input[@name="rev2"]/@value')[0])
        for form in forms
    }
    expected = {
        (revids[0], revids[3]),  # left pane: oldest
        (revids[0], revids[3]),  # left pane: older
        (revids[2], revids[3]),  # left pane: newer
        (revids[1], revids[2]),  # right pane: older
        (revids[1], revids[4]),  # right pane: newer and newest
    }
    assert pairs == expected
    assert all(form.get("method") == "get" and form.get("action") == diff_url for form in forms)


def test_history_shows_revisions_from_before_a_rename(client):
    """
    Regression test: history() built its ALL_REVS query from fqname.query,
    i.e. the item's current name. A rename does not retroactively update
    older revisions' indexed NAME, so a name-based query -- the normal case,
    since that's what every link to this page uses -- only matched
    revisions from after the rename. The Item History page silently
    dropped everything before it instead of erroring, so nothing signalled
    the history was incomplete.
    """
    create_user("moin", "Xiwejr622")
    login(client, "moin", "Xiwejr622")

    old_name = "OldHistoryName"
    new_name = "NewHistoryName"

    modify_item(client, old_name, make_modify_form_data(old_name, comment="first revision"))
    modify_item(client, old_name, make_modify_form_data(old_name, comment="before rename"))
    client.post(url_for("frontend.rename_item", item_name=old_name), data={"target": new_name, "comment": "renamed"})
    modify_item(client, new_name, make_modify_form_data(new_name, comment="after rename"))

    rv = client.get(url_for("frontend.history", item_name=new_name))
    assert rv.status_code == 200
    assert b"first revision" in rv.data
    assert b"before rename" in rv.data
    assert b"after rename" in rv.data


def test_history_offers_no_links_to_revisions(client):
    """
    Links to per-revision views (show, highlight, meta, download, ...) in the
    history would offer crawlers several urls per revision, each loading or
    rendering that revision. The row actions must be offered as buttons of a
    separate GET form instead.
    """
    create_user("moin", "Xiwejr622")
    login(client, "moin", "Xiwejr622")

    item_name = "HistoryActionsItem"
    revids = []
    for content in ("AAA\n", "BBB\n", "CCC\n"):
        modify_item(client, item_name, make_modify_form_data(item_name, content=content, comment=content))
        revids.append(flaskg.storage[item_name][CURRENT].meta[REVID])

    rv = client.get(url_for("frontend.history", item_name=item_name))
    assert rv.status_code == 200
    tree = etree.HTML(rv.data.decode())
    hrefs = tree.xpath("//a/@href")
    assert not [href for href in hrefs if any(revid in href for revid in revids)]
    assert tree.xpath('//form[@id="moin-history-actions"]/@method') == ["GET"]
    actions = tree.xpath('//button[@form="moin-history-actions"]/@formaction')
    for view in ("show_item", "highlight_item", "show_item_meta", "download_item"):
        assert url_for(f"frontend.{view}", item_name=item_name, rev=revids[0]) in actions
    # a row action button does what the link did
    rv = client.get(url_for("frontend.show_item_meta", item_name=item_name, rev=revids[0]))
    assert rv.status_code == 200


def test_diffraw_nonexistent_revid_returns_404(client):
    """
    Regression test: _diff_raw() indexed item[revid1]/item[revid2] without
    guarding the KeyError that a user-supplied revid naming a nonexistent
    revision raises, turning a /+diffraw request into an unhandled 500.
    """
    create_user("moin", "Xiwejr622")
    login(client, "moin", "Xiwejr622")

    item_name = "DiffRawItem"
    modify_item(client, item_name, make_modify_form_data(item_name, content="hello\n", comment="revision"))

    rv = client.get(url_for("frontend.diffraw", item_name=item_name, rev1="does-not-exist", rev2="also-does-not-exist"))
    assert rv.status_code == 404


def test_register_without_email_field_does_not_crash(client):
    """
    Regression test: RegistrationForm's email field had no Present()
    validator, so a POST that omits the email field entirely (e.g.
    scripted/bot traffic, not a real browser submission of the actual
    <form>) reached flatland's IsEmail validator with a None value and
    crashed with an unhandled AttributeError instead of just failing
    validation.
    """
    rv = client.post(
        url_for("frontend.register"),
        data={"register_username": "NoEmailUser", "register_password1": "Xiwejr622", "register_password2": "Xiwejr622"},
    )
    assert rv.status_code == 200


def test_register_with_malformed_email_is_rejected_not_crashed(client):
    """
    A present but invalid email must still be rejected normally -- only
    the missing/blank case was ever at risk of crashing.
    """
    rv = client.post(
        url_for("frontend.register"),
        data={
            "register_username": "BadEmailUser",
            "register_password1": "Xiwejr622",
            "register_password2": "Xiwejr622",
            "register_email": "not-an-email",
        },
    )
    assert rv.status_code == 200
    assert b"is not a valid email address" in rv.data


def test_register_with_valid_data_succeeds(client):
    """
    A normal, fully valid registration must still work.
    """
    rv = client.post(
        url_for("frontend.register"),
        data={
            "register_username": "GoodRegistrationUser",
            "register_password1": "Xiwejr622",
            "register_password2": "Xiwejr622",
            "register_email": "good-registration-user@example.org",
        },
    )
    assert rv.status_code == 302


def _wait_until(predicate, description):
    """
    Poll ``predicate`` until it holds, then wait one more second.

    The rollback (and creation) queue async index writers; polling until
    the expected index state is visible means those writers have drained,
    and the final second gives them a commit cycle to finish before the
    next store or test teardown touches the index directory again.
    """
    deadline = time.monotonic() + 4
    while not predicate():
        assert time.monotonic() < deadline, description
        time.sleep(0.05)
    time.sleep(1.0)  # async writer threads finish their commit cycle


@pytest.mark.parametrize("idx_name", ["all_revs", "latest_revs", "latest_meta"])
def test_register_under_sustained_index_lock_reports_busy_not_500(client, monkeypatch, idx_name):
    """
    A contention burst holding any one index write lock past the sync
    writer budget must not escape POST /+register as a 500, and must not
    leave a profile behind in the backend: discovery reads the index,
    so a backend-only profile would be invisible to the duplicate check
    and a retry would create a second account under the same name.
    """
    from moin.constants.keys import NAME, NAME_EXACT, NAMESPACE
    from moin.constants.namespaces import NAMESPACE_USERPROFILES
    from moin.storage.middleware import indexing as indexing_module
    from moin.user import User, search_users

    monkeypatch.setattr(indexing_module, "SYNC_WRITER_BUDGET", 0.6, raising=False)
    monkeypatch.setattr(indexing_module, "INDEXER_TIMEOUT", 0.6)

    def backend_profile_count(username):
        count = 0
        for backend_name, revid in current_app.storage.backend:
            meta = current_app.storage.backend.retrieve_meta(backend_name, revid)
            if meta.get(NAMESPACE) == NAMESPACE_USERPROFILES and username in (meta.get(NAME) or []):
                count += 1
        return count

    data = {
        "register_username": "LockedOutUser",
        "register_password1": "Xiwejr622",
        "register_password2": "Xiwejr622",
        "register_email": "locked-out-user@example.org",
    }

    # hold this index's write lock for the whole request, past the budget
    lock = current_app.storage.ix[idx_name].lock("WRITELOCK")
    assert lock.acquire()
    try:
        rv = client.post(url_for("frontend.register"), data=data)
    finally:
        lock.release()
    assert rv.status_code == 200
    assert b"very busy" in rv.data

    # nothing was stored: no backend profile, and the queued async
    # rollback deletes drain to no searchable account
    assert backend_profile_count("LockedOutUser") == 0

    def drained():
        # fresh searchers: documents() would reuse a cached snapshot
        # taken before the async deletes commit
        counts = []
        for idx in ("all_revs", "latest_revs", "latest_meta"):
            with current_app.storage.ix[idx].searcher() as searcher:
                counts.append(len(list(searcher.documents(**{NAME_EXACT: "LockedOutUser"}))))
        return counts == [0, 0, 0] and search_users(**{NAME_EXACT: "LockedOutUser"}) == []

    _wait_until(drained, "async rollback cleanup did not drain")

    # an index update over the backend finds nothing to resurrect
    current_app.storage.update()
    assert search_users(**{NAME_EXACT: "LockedOutUser"}) == []
    assert not User(name="LockedOutUser", password="Xiwejr622").valid

    # the retry starts clean and lands exactly one account
    rv = client.post(url_for("frontend.register"), data=data)
    assert rv.status_code == 302
    assert backend_profile_count("LockedOutUser") == 1
    assert len(search_users(**{NAME_EXACT: "LockedOutUser"})) == 1
    assert User(name="LockedOutUser", password="Xiwejr622").valid
    current_app.storage.update()
    assert len(search_users(**{NAME_EXACT: "LockedOutUser"})) == 1


def test_register_verification_mail_lock_reports_busy_not_500(client, monkeypatch):
    """
    Storing the recovery token takes the same sync writer path as the
    profile store. A lock held past the budget there must roll back the
    just-created profile -- it is still disabled and unverifiable
    without the token, and leaving it would answer the retry with
    "already belongs to somebody else" -- and answer busy, so the
    retry starts clean.
    """
    import time

    from moin.constants.keys import ALL_REVS, NAME_EXACT
    from moin.storage.middleware import indexing as indexing_module
    from moin.user import User, create_user as real_create_user, search_users

    monkeypatch.setattr(indexing_module, "SYNC_WRITER_BUDGET", 0.6, raising=False)
    monkeypatch.setattr(indexing_module, "INDEXER_TIMEOUT", 0.6)
    monkeypatch.setattr(current_app.cfg, "user_email_verification", True)

    lock = current_app.storage.ix[ALL_REVS].lock("WRITELOCK")
    lock_held = []

    def create_user_then_hold_lock(**kwargs):
        # real create_user, then hold the lock so only the following
        # verification-mail save (the recovery token) runs into it
        msg = real_create_user(**kwargs)
        if msg is None and not lock_held:
            assert lock.acquire()
            lock_held.append(True)
        return msg

    monkeypatch.setattr(views, "create_user", create_user_then_hold_lock)

    def profile_counts(username):
        # fresh searchers: documents() would reuse a cached snapshot
        # taken before the async deletes commit
        counts = []
        for idx in ("all_revs", "latest_revs", "latest_meta"):
            with current_app.storage.ix[idx].searcher() as searcher:
                counts.append(len(list(searcher.documents(**{NAME_EXACT: username}))))
        return counts

    data = {
        "register_username": "MailLockUser",
        "register_password1": "Xiwejr622",
        "register_password2": "Xiwejr622",
        "register_email": "mail-lock-user@example.org",
    }
    try:
        rv = client.post(url_for("frontend.register"), data=data)
    finally:
        if lock_held:
            lock.release()
    assert lock_held  # the mail save really ran under a held lock
    assert rv.status_code == 302  # busy flash, redirected, no 500
    rv = client.get(url_for("frontend.show_blank"))
    assert b"very busy" in rv.data

    # rolled back: no profile left in any index once the queued async
    # deletes drain, so the retry below starts clean
    _wait_until(lambda: profile_counts("MailLockUser") == [0, 0, 0], "rolled-back profile still indexed")
    time.sleep(1.0)  # no-op delete threads get a commit cycle
    assert search_users(**{NAME_EXACT: "MailLockUser"}) == []
    assert not User(name="MailLockUser", password="Xiwejr622").valid

    # a retry with the same credentials now creates exactly one account
    # (disabled until the verification mail arrives)
    client.post(url_for("frontend.register"), data=data)
    _wait_until(lambda: profile_counts("MailLockUser") == [1, 1, 1], "retry did not index exactly one profile")
    time.sleep(1.0)  # no-op delete threads get a commit cycle
    assert len(search_users(**{NAME_EXACT: "MailLockUser"})) == 1


def test_usersettings_ui_without_natural_fields_does_not_crash(client):
    """
    Regression test: Natural = AnyInteger.validated_by(ValueAtLeast(0))
    silently dropped AnyInteger's inherited Converted() validator, since
    .validated_by() replaces a validator list rather than appending to
    it. edit_rows and results_per_page (both Natural, neither optional)
    had no guard left to catch a missing value before ValueAtLeast(0),
    so a POST that omits them reached it with a None value and crashed
    with an unhandled TypeError instead of failing validation normally.
    """
    create_user("moin", "Xiwejr622")
    login(client, "moin", "Xiwejr622")

    rv = client.post(url_for("frontend.usersettings"), data={"part": "ui", "css_file": ""})
    assert rv.status_code == 200
    assert b"is not correct" in rv.data


def test_usersettings_ui_with_negative_value_is_rejected_not_crashed(client):
    """
    A present but invalid (negative) value must still be rejected
    normally -- only the missing/blank case was ever at risk of
    crashing.
    """
    create_user("moin", "Xiwejr622")
    login(client, "moin", "Xiwejr622")

    rv = client.post(
        url_for("frontend.usersettings"),
        data={"part": "ui", "css_file": "", "edit_rows": "-1", "results_per_page": "50"},
    )
    assert rv.status_code == 200
    assert b"must be greater than or equal to 0" in rv.data


def test_usersettings_ui_with_valid_data_succeeds(client):
    """
    A normal, fully valid settings update must still work.
    """
    create_user("moin", "Xiwejr622")
    login(client, "moin", "Xiwejr622")

    rv = client.post(
        url_for("frontend.usersettings"),
        data={"part": "ui", "css_file": "", "edit_rows": "10", "results_per_page": "25"},
    )
    assert rv.status_code == 200
    assert b'name="edit_rows" value="10"' in rv.data
    assert b'name="results_per_page" value="25"' in rv.data


def test_search_with_invalid_regex_does_not_crash(client, monkeypatch):
    """
    Regression test: search() used to catch re.PatternError for an invalid
    regex term, but PatternError only exists on Python 3.13+, so on 3.11/3.12
    the except clause itself raised AttributeError -- seen in production as
    "module 're' has no attribute 'PatternError'".
    """
    import re
    from whoosh.searching import Searcher

    def fake_search(self, *args, **kwargs):
        raise re.error("bad regex")

    monkeypatch.setattr(Searcher, "search", fake_search)

    rv = client.get(url_for("frontend.search"), query_string={"q": "test"})
    assert rv.status_code == 200
    assert b"invalid regex" in rv.data


def test_search_history_with_wildcard_does_not_crash(client):
    """
    Regression test: search() unconditionally included NAMENGRAM (and
    SUMMARYNGRAM, CONTENTNGRAM) in its query_parser field list, but those
    fields only exist in the LATEST_REVS index schema, not ALL_REVS's --
    searching with history=True (idx_name=ALL_REVS) reached whoosh's
    wildcard/regex matcher with a field that doesn't exist in that
    index's actual schema, raising an unhandled
    KeyError: "No field named 'namengram'". A plain (non-wildcard) query
    term doesn't hit this, since Term queries don't need to resolve the
    field against the index reader's schema the way pattern queries do.
    """
    rv = client.get(url_for("frontend.search"), query_string={"q": "*test*", "history": "1"})
    assert rv.status_code == 200


def test_search_wildcard_still_finds_ngram_matches(client):
    """
    A normal (non-history) wildcard search must still match via
    NAMENGRAM -- only the ALL_REVS/history case should drop it.
    """
    create_user("moin", "Xiwejr622")
    login(client, "moin", "Xiwejr622")
    modify_item(client, "WildcardTargetItem", make_modify_form_data("WildcardTargetItem", content="some content"))

    rv = client.get(url_for("frontend.search"), query_string={"q": "*Wildcard*"})
    assert rv.status_code == 200
    assert b"WildcardTargetItem" in rv.data


def test_search_boolajax_without_q_does_not_crash(client):
    """
    Regression test: /+search with ?boolajax=1 but no q had the ajax branch
    pass the missing q (None) to StandardAnalyzer, which raised
    AssertionError (None is not unicode) as an unhandled 500 on a trivial
    anonymous GET. Both the ajax and non-ajax branches now default a missing
    q to "" so the analyzer and query parser see "" instead of None.
    """
    rv = client.get(url_for("frontend.search"), query_string={"boolajax": "1"})
    assert rv.status_code == 200


def test_search_hit_without_comment_does_not_crash(client):
    """
    Regression test: a revision may have no comment field at all (Item._save
    only sets it when a comment is given). The search results template called
    result.highlights("comment") unconditionally, and whoosh raises
    KeyError: "Field 'comment' is not stored." for such hits.
    """
    from moin.app import before_wiki, teardown_wiki
    from moin.items import Item

    meta = {"contenttype": "text/x.moin.wiki;charset=utf-8", "itemtype": "default"}
    with current_app.test_request_context("/"):
        before_wiki()
        try:
            Item.create("NoCommentItem")._save(meta, "uniqueword text", comment=None)
        finally:
            teardown_wiki("")

    rv = client.get(url_for("frontend.search"), query_string={"q": "uniqueword"})
    assert rv.status_code == 200
    assert b"NoCommentItem" in rv.data


def test_item_view_with_invalid_highlight_regex_does_not_crash(client):
    """An item view with invalid ?regex= must render content, not the error box."""
    create_user("testuser_hl", "Testpass123")
    login(client, "testuser_hl", "Testpass123")
    modify_item(client, "HighlightTestPage", make_modify_form_data("HighlightTestPage", content="hello world content"))
    # "[[[" is actually invalid ([[[] is a valid char class matching "[")
    rv = client.get("/HighlightTestPage", query_string={"regex": "[[["})
    assert rv.status_code == 200
    assert b"hello world content" in rv.data
    assert b"An error happened" not in rv.data
    # valid regex still highlights
    rv2 = client.get("/HighlightTestPage?regex=hello")
    assert rv2.status_code == 200
    assert b"moin-highlight" in rv2.data


def test_item_view_with_catastrophic_highlight_regex_is_bounded(client):
    """An item view with a ReDoS ?regex= must render content in bounded time (issue #2234)."""
    create_user("testuser_redos", "Testpass123")
    login(client, "testuser_redos", "Testpass123")
    content = "a" * 40 + "!"
    modify_item(client, "ReDoSTestPage", make_modify_form_data("ReDoSTestPage", content=content))
    for regex in ["(a|a)+$", 'r"(a|a)+$"']:
        t0 = time.monotonic()
        rv = client.get("/ReDoSTestPage", query_string={"regex": regex})
        assert time.monotonic() - t0 < 10
        assert rv.status_code == 200
        assert content.encode() in rv.data
        assert b"moin-highlight" not in rv.data


def _start_edit_then_store_concurrent_rev_with_same_number(client, name):
    """
    Create revisions 1 and B (number 2) of item <name>, let the logged-in user start
    editing B (this records B's revid in the edit draft), then store a revision C
    like a concurrent writer that had read revision 1 would: also numbered 2.

    Return the revisions B and C.
    """
    modify_item(client, name, make_modify_form_data(name, content="one\ntwo\nthree\n"))
    rev1_meta = dict(flaskg.storage[name][CURRENT].meta)
    modify_item(client, name, make_modify_form_data(name, content="one\ntwo\nthree\nfour\n"))
    rev_b = flaskg.storage[name][CURRENT]
    assert rev_b.meta[REV_NUMBER] == 2

    assert client.get(url_for("frontend.modify_item", item_name=name)).status_code == 200

    meta = {k: v for k, v in rev1_meta.items() if k not in (REVID, DATAID, SIZE, MTIME, HASH_ALGORITHM)}
    meta.update({PARENTID: rev1_meta[REVID], REV_NUMBER: 2, COMMENT: "concurrent"})
    flaskg.unprotected_storage[name].store_revision(meta, BytesIO(b"ONE\ntwo\nthree\n"))
    rev_c = flaskg.storage[name][CURRENT]
    assert rev_c.revid != rev_b.revid
    assert rev_c.meta[REV_NUMBER] == rev_b.meta[REV_NUMBER]
    return rev_b, rev_c


def test_modify_detects_conflict_despite_equal_rev_number(client):
    """
    Regression test: the edit conflict check on Save compared revision numbers
    (draft rev_number < current rev_number). Revision numbers are not unique:
    two concurrent saves based on the same revision both get number N+1. If the
    user started editing one of them and the other one became current, the
    numbers were equal, no conflict was detected and the save silently dropped
    the other change. The check now compares the revid the edit started from
    with the current revid.
    """
    create_user("moin", "Xiwejr622")
    login(client, "moin", "Xiwejr622")
    name = "ConflictItem"
    _start_edit_then_store_concurrent_rev_with_same_number(client, name)

    # user saves their edit of revision B
    modify_item(client, name, make_modify_form_data(name, content="one\nTWO\nthree\nfour\n", comment="mine"))

    current = flaskg.storage[name][CURRENT]
    assert current.meta[COMMENT].startswith("CONFLICT")
    text = current.data.read().decode("utf-8")
    assert "ONE" in text  # the concurrent change was merged, not lost
    assert "TWO" in text  # the user's change was saved


def test_modify_warns_after_lock_timeout_despite_equal_rev_number(client):
    """
    Regression test: when the user's edit lock is gone and they open the editor
    again, lock_item() warns if someone else updated the item meanwhile. It
    compared revision numbers (current rev_number > draft rev_number), so it did
    not warn when the other update got the same number as the revision the user
    started editing. It now compares the revid the edit started from with the
    current revid.
    """
    create_user("moin", "Xiwejr622")
    login(client, "moin", "Xiwejr622")
    name = "LockTimeoutItem"
    _start_edit_then_store_concurrent_rev_with_same_number(client, name)

    # the user's edit lock timed out and the other editor's session ended: no lock row left
    con = sqlite3.connect(os.path.join(current_app.cfg.instance_dir, SQL, DB_NAME))
    with con:
        con.execute("DELETE FROM editlock")
    con.close()

    rv = client.get(url_for("frontend.modify_item", item_name=name))
    assert rv.status_code == 200
    assert b"after your edit lock timed out" in rv.data


def _sitemap_chain(client, length=7):
    """Create items Chain0 -> Chain1 -> ... -> Chain<length-1>, each linking to the next one."""
    create_user("moin", "Xiwejr622")
    login(client, "moin", "Xiwejr622")
    for i in range(length):
        name = f"Chain{i}"
        content = f"[[Chain{i + 1}]]\n" if i < length - 1 else "the end\n"
        modify_item(client, name, make_modify_form_data(name, content=content))


def _sitemap_tree(rv):
    """Return the item names listed in the forward and backward reference trees of a sitemap."""
    assert rv.status_code == 200
    tree = etree.HTML(rv.data.decode())
    forward, backward = (
        [name.strip() for name in ul.xpath('.//a[contains(@class, "moin-fqname")]/text()')]
        for ul in tree.xpath("//h2/following-sibling::ul[1]")
    )
    cut = [
        bool(h2.xpath('following-sibling::*[1][self::ul]/following-sibling::*[1][@class="moin-sitemap-cut"]'))
        for h2 in tree.xpath("//h2")
    ]
    return forward, backward, cut


def test_sitemap_depth_is_limited(client):
    """The site map must not walk the whole link graph: by default it stops 3 levels below the item."""
    _sitemap_chain(client)
    forward, backward, cut = _sitemap_tree(client.get(url_for("frontend.sitemap", item_name="Chain0")))
    assert forward == ["Chain1", "Chain2", "Chain3"]
    assert backward == []
    assert cut == [True, False]
    forward, backward, cut = _sitemap_tree(client.get(url_for("frontend.sitemap", item_name="Chain6")))
    assert forward == []
    assert backward == ["Chain5", "Chain4", "Chain3"]
    assert cut == [False, True]
    # close to the end of the chain, nothing is cut
    forward, backward, cut = _sitemap_tree(client.get(url_for("frontend.sitemap", item_name="Chain4")))
    assert forward == ["Chain5", "Chain6"]
    assert cut[0] is False


def test_sitemap_lists_items_at_shortest_distance(client):
    """
    An item reachable on a long and on a short path must be listed (once) where the short path
    ends. Otherwise the depth limit would hide links that are within the limit: here, a
    depth-first walk would find E via B and D at level 3 (and stop there), so F would be missing.
    """
    create_user("moin", "Xiwejr622")
    login(client, "moin", "Xiwejr622")
    links = {"A": "BC", "B": "D", "C": "E", "D": "E", "E": "F", "F": ""}
    for name, targets in links.items():
        content = " ".join(f"[[Dia{target}]]" for target in targets) or "the end"
        modify_item(client, f"Dia{name}", make_modify_form_data(f"Dia{name}", content=content + "\n"))
    forward, backward, cut = _sitemap_tree(client.get(url_for("frontend.sitemap", item_name="DiaA")))
    # B (with D below it), then C (with E and, below that, F)
    assert forward == ["DiaB", "DiaD", "DiaC", "DiaE", "DiaF"]
    forward, backward, cut = _sitemap_tree(client.get(url_for("frontend.sitemap", item_name="DiaF")))
    # E (level 1), C and D (level 2), A and B (level 3): A is found via C first
    assert backward == ["DiaE", "DiaC", "DiaA", "DiaD", "DiaB"]


def test_sitemap_items_are_limited(client, monkeypatch):
    """Independent of the depth, the links of at most sitemap_max_items items are looked up."""
    _sitemap_chain(client)
    monkeypatch.setattr(current_app.cfg, "sitemap_max_depth", None)
    monkeypatch.setattr(current_app.cfg, "sitemap_max_items", 3)
    forward, backward, cut = _sitemap_tree(client.get(url_for("frontend.sitemap", item_name="Chain0")))
    # Chain0, Chain1 and Chain2 were looked up, so Chain3 is listed, but not followed
    assert forward == ["Chain1", "Chain2", "Chain3"]
    assert cut[0] is True
    monkeypatch.setattr(current_app.cfg, "sitemap_max_items", None)
    forward, backward, cut = _sitemap_tree(client.get(url_for("frontend.sitemap", item_name="Chain0")))
    assert forward == [f"Chain{i}" for i in range(1, 7)]
    assert cut == [False, False]
