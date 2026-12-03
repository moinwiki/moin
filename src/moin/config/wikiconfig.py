"""
MoinMoin Wiki Configuration - see https://moin-20.readthedocs.io/en/latest/admin/configure.html

This file should be customized before creating content and adding user registrations.
If settings are changed after adding content and users then the indexes may
require rebuilding.

This starting configuration will run moin using the built-in server to serve files
to browsers running on the local PC. The starting security settings below are secure,
allowing only read access for anonymous users to any wiki items loaded via CLI commands
(e.g. help items) and "registration_only_by_superuser = True".
Edit the "acl_functions" and "acls" variables below to adjust these restrictions.
Create superuser and supereditor names and wikigroups as required
before allowing public access with a more robust server.

If this will be a private single-user wiki with no public access, then change the line:
    registration_only_by_superuser = True
to:
    registration_only_by_superuser = False
and change four lines containing:
    before='YOUR-SUPER-EDITOR:read,write,create,destroy,admin',
to:
    before='All:read,write,create,destroy,admin',
and change:
    edit_locking_policy = 'lock'
to:
    edit_locking_policy = None
optional change:
    sitename = 'My MoinMoin'
Done!
"""

from __future__ import annotations

import os

from moin.config import AclConfig, IndexStorageConfig
from moin.config.default import DefaultConfig
from moin.utils.interwiki import InterWikiMap
from moin.storage import create_mapping
from moin.constants.namespaces import (
    NAMESPACE_DEFAULT,
    NAMESPACE_USERPROFILES,
    NAMESPACE_USERS,
    NAMESPACE_HELP_COMMON,
    NAMESPACE_HELP_EN,
)


class Config(DefaultConfig):

    # These paths are usually correct.
    # See https://moin-20.readthedocs.io/en/latest/admin/configure.html#directory-structure
    wikiconfig_dir = os.path.abspath(os.path.dirname(__file__))
    instance_dir = os.path.join(wikiconfig_dir, "wiki")
    data_dir = os.path.join(instance_dir, "data")
    index_storage = IndexStorageConfig(name="FileStorage", args=(os.path.join(instance_dir, "index"),), kwargs={})

    # store custom logos, CSS, templates, etc. here
    wiki_local_dir = os.path.join(wikiconfig_dir, "wiki_local")

    # Set up Moin to serve static files, or configure your web server to serve static files
    serve_files = {"wiki_local": wiki_local_dir}
    docs = os.path.join(wikiconfig_dir, "docs", "_build", "html")
    if os.path.isdir(docs):
        serve_files["docs"] = docs
    else:
        # change target if a specific release or language is available
        serve_files["external_docs"] = "https://moin-20.readthedocs.io/en/latest/"

    # Copy templates/snippets.html to the directory below and edit as required to customize logos, etc.
    template_dirs = [wiki_local_dir]

    # It is required that you set interwikiname to a unique, stable, and non-empty name.
    interwikiname = "MyMoinMoin"
    # Load the interwiki map from intermap.txt
    try:
        interwiki_map = InterWikiMap.from_file(os.path.join(wikiconfig_dir, "intermap.txt")).iwmap
    except FileNotFoundError:
        interwiki_map = {}
    # We must add entries for 'Self' and our interwikiname;
    # if you are not running the built-in desktop server change these to your wiki URL
    interwiki_map[interwikiname] = "http://127.0.0.1:8080/"
    interwiki_map["Self"] = "http://127.0.0.1:8080/"

    # Sitename is displayed in the heading of all wiki pages
    sitename = "My MoinMoin"

    # search "pytz timezones" for values; logged-in users can choose a timezone by updating Settings > Personal
    timezone_default = "UTC"

    # See https://www.moinmo.in/ThemeMarket for contributed Moin 2 themes
    theme_default = "topside"  # suported themes include modernized, focus, basic, topside_cms

    # Prevent multiple users from editing an item at the same time
    edit_locking_policy = "lock"
    edit_lock_time = 20  # minutes, resets when the Preview button is clicked

    # Number of quicklinks to show in the navigation bar; mouseover shows all
    # Only the modernized theme supports this
    expanded_quicklinks_size = 5

    # Read about PRIVACY ISSUES in the docs before uncommenting the line below to use Gravatars
    # user_use_gravatar = True
    # user_gravatar_default_img = "blank"  # or "mp", "identicon", "monsterid", "wavatar", "retro", "robohash".
    # you can also supply a publicly available image URL with user_gravatar_default_img,
    # see https://docs.gravatar.com/api/avatars/images/ for details

    # to deactivate the discussion feature uncomment the following line
    # supplementation_item_names = []

    # Read about SECURITY ISSUES in the docs before uncommenting the line below that allows users
    # to edit style attributes in HTML and Markdown items
    allow_style_attributes = True

    # Password checker configuration
    # - Default: passwords are required to be => 8 characters with minimum of 5 unique characters
    # from moin.config.default import DefaultPasswordChecker
    # password_checker = DefaultPasswordChecker(min_length=8, min_different=5)
    # - No password length or quality checking
    # password_checker = None

    # configure email, set mail_from and mail_smarthost to enable email functionality
    # mail_from = "wiki <wiki@example.org>"  # the "from:" address [Unicode]
    # SMTP server, e.g. "mail.provider.com" with optional `:port` appendix, which defaults to 25
    # mail_smarthost = "smtp.example.org"
    # mail_username = "smtp_username"  # if you need to use SMTP AUTH at your mail_smarthost:
    # mail_password = "smtp_password"
    # mail_local_hostname = "wiki.example.org"  # host name of this server, default: looked up via DNS

    # list of admin emails
    admin_emails = []
    # if True send tracebacks to admins
    email_tracebacks = False

    # New user registration option; if set to True use the command line to create the first superuser:
    #  moin account-create --name MyName --email MyName@x.x --password ********
    registration_only_by_superuser = True  # True disables self-registration, recommended for public wikis
    registration_hint = (
        "To contribute to this wiki as an editor send an email with your preferred UserName to XXX@XXX.XXX."
    )

    # if registration_only_by_superuser=False then making this True verifies a working email address
    # for users who self-register
    user_email_verification = False

    #
    # Content Security Policy Profiles
    #
    csp_profiles = {
        "default": {
            # enforced rules
            "rules": {},
            # report-only rules
            "rules-report-only": {
                "default-src": [
                    "http://localhost:*",
                    "https://moinmo.in",
                    "https://*.moinmo.in",
                    "http://www.xkcd.com",
                ],
                "script-src": "'strict-dynamic' @nonce @self",
                "style-src-attr": "@nonce",
                "style-src-elem": "@self @nonce",
                "base-uri": "'none'",
                "form-action": "@self",
                "frame-ancestors": "@self",
                "frame-src": ["@self", "http://www.xkcd.com", "https://moinmo.in", "https://docs.python.org"],
                "img-src": ["@self", "data:"],
                "object-src": [
                    "@self",
                    "http://www.xkcd.com",
                    "https://static.moinmo.in",
                    "https://moinmo.in",
                    "https://docs.python.org",
                ],
                "trusted-types": "elix moin svgedit tablesorter",
                "require-trusted-types-for": "'script'",
                "report-uri": "/+cspreport/log",
            },
        }
    }

    # Limit of reports logged per day; a negative value means no limit.
    # content_security_policy_limit_per_day = 100

    # Define the super user who will have access to administrative functions like user registration,
    # password reset, disabling users, etc.
    acl_functions = "YOUR-SUPER-USER-NAME:superuser"
    # OR, if you have a large active wiki with many administrators and editors you may want to
    # create a ConfigGroup or a WikiGroup. Group names may be used in place of user names
    # above and in ACL rules defined below. Read about it here:
    # https://moin-20.readthedocs.io/en/latest/admin/configure.html#group-backend-configuration

    # File Storage backends are recommended for most wikis
    uri = f"stores:fs:{data_dir}/%(backend)s/%(kind)s"  # use file system for storage
    # uri_sql_1 = 'stores:sqlite:{0}/mywiki_%(backend)s_%(kind)s.db'.format(data_dir)  # sqlite, 1 table per db
    # uri_sql_2 = 'stores:sqlite:{0}/mywiki_%(backend)s.db::%(kind)s'.format(data_dir)  # sqlite, 2 tables per db
    # sqlite via SQLAlchemy
    # uri_sqla_1 = 'stores:sqla:sqlite:///{0}/mywiki_%(backend)s_%(kind)s.db'.format(data_dir)  # 1 table per db
    # uri_sqla_2 = 'stores:sqla:sqlite:///{0}/mywiki_%(backend)s.db:%(kind)s'.format(data_dir)  # 2 tables per db

    namespaces = {
        # maps namespace name -> backend name
        # these 3 standard namespaces are required, these have separate backends
        NAMESPACE_DEFAULT: "default",
        NAMESPACE_USERS: "users",
        NAMESPACE_USERPROFILES: "userprofiles",
        # namespaces for editor help files are optional, if unwanted delete here and in backends and acls
        NAMESPACE_HELP_COMMON: "help-common",  # contains media files used by other language helps
        NAMESPACE_HELP_EN: "help-en",  # replace this with help-de, help-ru, help-pt_BR etc.
        # define custom namespaces using the default backend
        # 'foo': 'default',
        # custom namespace with a separate backend (stored in wiki/data/bar, see 'moin backend-create')
        # 'bar': 'bar',
    }
    backends: dict[str, str | None] = {
        # maps backend name -> storage
        # all values in `namespaces` dict must be defined as keys in `backends` dict
        "default": uri,
        "users": uri,
        "userprofiles": uri,
        # help namespaces are optional
        "help-common": uri,
        "help-en": uri,
        # required for foo and bar namespaces as defined above
        # 'foo': uri,
        # 'bar': uri,
    }
    acls = {
        # maps namespace name -> acl configuration dict for that namespace
        #
        # One way to customize this for large wikis is to create a TrustedEditorsGroup item with
        # ACL = "TrustedEditorsGroup:read,write All:"
        # add a list of user names under the item's User Group metadata heading. Item content does not matter.
        # Every user in YOUR-TRUSTED-EDITOR-GROUP will be able to add/delete users.
        #
        # most wiki data will be stored in NAMESPACE_DEFAULT
        NAMESPACE_DEFAULT: AclConfig(
            before="YOUR-SUPER-EDITOR:read,write,create,destroy,admin",
            default="YOUR-TRUSTED-EDITORS-GROUP:read,write,create All:read",
            after="",
            hierarchic=False,
        ),
        # user home pages should be stored here
        NAMESPACE_USERS: AclConfig(
            before="YOUR-SUPER-EDITOR:read,write,create,destroy,admin",
            default="YOUR-TRUSTED-EDITORS-GROUP:read,write,create All:read",
            after="",
            # True enables possibility of an admin creating ACL rules for a user's subpages
            hierarchic=True,
        ),
        # contains user data that must be kept secret, dis-allow access for all
        NAMESPACE_USERPROFILES: AclConfig(before="All:", default="", after="", hierarchic=False),
        # editor help namespacess are optional
        "help-common": AclConfig(
            before="YOUR-SUPER-EDITOR:read,write,create,destroy,admin",
            default="YOUR-TRUSTED-EDITORS-GROUP:read,write,create All:read",
            after="",
            hierarchic=False,
        ),
        "help-en": AclConfig(
            before="YOUR-SUPER-EDITOR:read,write,create,destroy,admin",
            default="YOUR-TRUSTED-EDITORS-GROUP:read,write,create All:read",
            after="",
            hierarchic=False,
        ),
    }

    # TODO If there is a future change that requires wiki admins to merge this wikiconfig with the customized wikiconfig
    # then remove the "uri" parameter in create mapping below and in storage/__init__.py.
    namespace_mapping, backend_mapping, acl_mapping = create_mapping(uri, namespaces, backends, acls)
    # define mapping of namespaces to unique root items (home pages within namespaces).
    root_mapping = {"users": "UserHome"}
    # default root, use this value by default for all namespaces
    default_root = "Home"

    # Enable only selected content types for new items. Default: [] (all types enabled).
    # contenttype_enabled = ['MoinMoin', 'PDF', 'PNG', 'JPEG']
    # Disable selected content types for new items. Ignored if contenttype_enabled is set.
    # contenttype_disabled = ['Binary File', 'TAR', 'TGZ', 'ZIP', 'SVGDRAW', ]

    # add or remove packages - see https://github.com/xstatic-py/xstatic for info about xstatic
    # it is uncommon to change these because of local customizations

    # names below must be package names
    mod_names = ["font_awesome", "svgedit_moin", "pygments"]


# Start of Framework configuration - Flask and its extensions
MOINCFG = Config  # adding MOINCFG=<path> to OS environment overrides CWD
# Flask settings - see the flask documentation about their meaning - caps required
SECRET_KEY = "WARNING: set this to a unique string to create secure cookies"
DEBUG = False  # ignored by the built-in server
TESTING = False  # if True the built-in server will detect source file changes and restart
# per https://flask.palletsprojects.com/en/stable/web-security/#set-cookie-options

SESSION_COOKIE_SECURE = False  # flask default is False
SESSION_COOKIE_HTTPONLY = True  # flask default is True
SESSION_COOKIE_SAMESITE = "Lax"  # flask default is None
# SESSION_COOKIE_NAME = 'session'
# from datetime import timedelta  # next line requires this
# PERMANENT_SESSION_LIFETIME = timedelta(days=31)

# Set a default cache expiration time of 1 day
SEND_FILE_MAX_AGE_DEFAULT = 86400

# USE_X_SENDFILE = False
# LOGGER_NAME = 'MoinMoin'
# set TRUSTED_HOSTS to prevent host header injection (e.g. for public or intranet wikis)
TRUSTED_HOSTS = ["localhost", "127.0.0.1"]  # add your webserver hostnames

# Following 3 lines are required for sending mails from CLI commands (e.g. account-password)
# SERVER_NAME = "localhost:5000"  # The hostname your wiki uses
# APPLICATION_ROOT = "/"  # Base prefix of your wiki (e.g. "/wiki" if behind a prefix)
# PREFERRED_URL_SCHEME = "https"  # Protocol you want URLs to use

# config for flask-cache
# CACHE_TYPE = 'filesystem'
# CACHE_DIR = '/path/to/flask-cache-dir'
# CACHE_DEFAULT_TIMEOUT = 300  # seconds
# CACHE_THRESHOLD = 500  # maximum number of items before it starts deleting some

# config for flask-theme
# THEME_PATHS = os.path.join(Config.instance_dir, "themes")
