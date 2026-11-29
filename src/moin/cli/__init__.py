# Copyright: 2000-2002 Juergen Hermann <jh@web.de>
# Copyright: 2006,2011 MoinMoin:ThomasWaldmann
# Copyright: 2023-2024 MoinMoin:UlrichB
# License: GNU GPL v2 (or any later version), see LICENSE.txt for details.

"""
MoinMoin - CLI entry points and command registrations.
"""

import click
import sys

from flask.cli import FlaskGroup

from moin import log
from moin.app import create_app
from moin.cli.maint import (
    backend,
    create_instance,
    dump_html,
    index,
    modify_item,
    set_meta,
    serialization,
    reduce_revisions,
    validate_metadata,
)
from moin.cli.account import create, disable, resetpw
from moin.cli.migration.moin19 import import19

logging = log.getLogger(__name__)


def Help():
    """Moin quick help."""
    print("""\
Quick help / most important commands overview:

  moin create-instance  # Create wikiconfig and instance directories

  moin index-create     # Create empty indexes and storage

  moin run              # Run Moin's built-in web server

  moin import19         # Import wiki data from Moin 1.9


For more information please run:

  moin --help

  moin <subcommand> --help

or read the documentation at https://moin-20.readthedocs.io/
""")


# @click.option('--config', required=False, default=None)
@click.group(cls=FlaskGroup, create_app=create_app, invoke_without_command=True)
@click.pass_context
def cli(ctx):
    """Moin extensions to the Flask CLI."""
    logging.debug("invoked_subcommand: %s", ctx.invoked_subcommand)
    if ctx.invoked_subcommand is None:
        Help()
    sys.stdout.reconfigure(encoding="utf-8")


@cli.command("help", help="Quick help")
def _Help():
    Help()


cli.add_command(create_instance.cli_CreateInstance)

cli.add_command(index.cli_IndexCreate)
cli.add_command(index.IndexBuild)
cli.add_command(index.IndexUpdate)
cli.add_command(index.IndexDestroy)
cli.add_command(index.IndexMove)
cli.add_command(index.cli_IndexOptimize)
cli.add_command(index.IndexDump)

cli.add_command(backend.cli_BackendCreate)

cli.add_command(serialization.Serialize)
cli.add_command(serialization.Deserialize)

cli.add_command(dump_html.Dump)

cli.add_command(create.CreateUser)
cli.add_command(disable.DisableUser)
cli.add_command(resetpw.SetPassword)

cli.add_command(modify_item.GetItem)
cli.add_command(modify_item.PutItem)
cli.add_command(modify_item.LoadHelp)
cli.add_command(modify_item.DumpHelp)
cli.add_command(modify_item.LoadWelcome)

cli.add_command(reduce_revisions.ReduceRevisions)

cli.add_command(set_meta.SetMeta)
cli.add_command(validate_metadata.cli_ValidateMetadata)

cli.add_command(import19.ImportMoin19)
