# Copyright: 2026 MoinMoin project
# License: GNU GPL v2 (or any later version), see LICENSE.txt for details.

"""
MoinMoin - CLI command to create the missing storage directories of filesystem backends.

This is needed after adding a new backend to the configuration of an existing wiki:
the storage of a new backend is not created automatically, and ``moin index-create``
refuses to run on a wiki that already has an index.

Only missing directories of filesystem stores get created. Existing directories, their
contents, other store types and the indexes are left untouched, so the command can be
run repeatedly.
"""

from __future__ import annotations

import os

import click

from flask.cli import FlaskGroup

from moin import current_app, log
from moin.app import create_app
from moin.config import BackendMapping
from moin.storage.backends import BackendBase
from moin.storage.backends.stores import Backend as StoresBackend
from moin.storage.stores import fs

logging = log.getLogger(__name__)


class BackendCreateError(Exception):
    """
    Raised if the backend selection is invalid; nothing has been created then.
    """


def _fs_store_paths(backend: BackendBase) -> list[str] | None:
    """
    Return the meta and data store paths of a filesystem stores backend, None for other backends.
    """
    if (
        isinstance(backend, StoresBackend)
        and isinstance(backend.meta_store, fs.BytesStore)
        and isinstance(backend.data_store, fs.FileStore)
    ):
        return [backend.meta_store.path, backend.data_store.path]
    return None


def create_backend_dirs(
    backend_mapping: BackendMapping, backend_names: list[str] | None = None
) -> dict[str, list[tuple[str, str]]]:
    """
    Create the missing store directories of the selected filesystem backends.

    :param backend_mapping: Mapping of backend names to backends (usually ``cfg.backend_mapping``).
    :param backend_names: Names of the backends to create. Unknown names and backends that do not
                          use filesystem stores are rejected. If None, all backends are selected and
                          backends that do not use filesystem stores are skipped.
    :return: Mapping of backend name to a list of (path, status) tuples, status being
             "created", "exists", "skipped (read-only)" or "skipped (not a filesystem backend)".
    :raises BackendCreateError: If the selection is invalid. Nothing is created in that case.
    """
    explicit = backend_names is not None
    if explicit and not backend_names:
        raise BackendCreateError("No backend names given.")
    if backend_names is None:
        backend_names = list(backend_mapping)

    unknown = [name for name in backend_names if name not in backend_mapping]
    if unknown:
        raise BackendCreateError(
            f"Unknown backend(s): {', '.join(unknown)}. Configured backends: {', '.join(backend_mapping)}."
        )

    plan: dict[str, list[str] | str] = {}
    for name in backend_names:
        backend = backend_mapping[name]
        if backend.read_only:
            plan[name] = "skipped (read-only)"
            continue
        paths = _fs_store_paths(backend)
        if paths is None:
            if explicit:
                raise BackendCreateError(
                    f"Backend '{name}' does not use filesystem stores, refusing to create it. "
                    "Only filesystem backends are supported."
                )
            plan[name] = "skipped (not a filesystem backend)"
            continue
        plan[name] = paths

    result: dict[str, list[tuple[str, str]]] = {}
    for name, paths in plan.items():
        if isinstance(paths, str):
            result[name] = [("", paths)]
            continue
        result[name] = []
        for path in paths:
            if os.path.isdir(path):
                status = "exists"
            else:
                os.makedirs(path)
                status = "created"
            result[name].append((path, status))
    return result


@click.group(cls=FlaskGroup, create_app=create_app)
def cli():
    pass


@cli.command("backend-create", help="Create missing filesystem backend storage")
@click.option("--backends", "-b", type=str, required=False, help="Backend names to create (comma separated).")
@click.option(
    "--all-backends", "-a", is_flag=True, help="Create all configured filesystem backends (default without -b)."
)
def cli_BackendCreate(backends=None, all_backends=False):
    if backends is None:
        backend_names = None
    elif all_backends:
        logging.error("Error: use either --backends or --all-backends.")
        raise SystemExit(1)
    else:
        backend_names = [name.strip() for name in backends.split(",") if name.strip()]
        if not backend_names:
            logging.error(f"Error: no backend names given in --backends {backends!r}.")
            raise SystemExit(1)

    try:
        result = create_backend_dirs(current_app.cfg.backend_mapping, backend_names)
    except (BackendCreateError, OSError) as e:
        logging.error(f"Error: {e}")
        raise SystemExit(1)

    for name, entries in result.items():
        for path, status in entries:
            if path:
                logging.info(f"backend '{name}': {path}: {status}")
            else:
                logging.info(f"backend '{name}': {status}")
