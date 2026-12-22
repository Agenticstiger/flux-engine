# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The files a table of a parent's lifetimes travels in, from the process that made it to a pool's workers.

A run with workers puts the columns its parent emit's slices handed back together into one
:class:`~flux_engine.generator.lifetimes.Lifetimes` (:func:`~flux_engine.generator.lifetimes.assemble`).
:func:`export` writes it as plain ``.npy`` files into a directory the pool made for the run, and each
worker adopts it (:func:`adopt`): the files are mapped read-only, so that the pages are shared by the file system and
a worker holds no copy of its own. A worker reads only the paths in the slice it was handed, made by the
process that started the pool, and a file it cannot trust (not a plain file it owns, wrong values, wrong
number of them) is a table it does not keep: the child makes the parent rows, and the bytes are the same.

The pattern is joblib's (BSD-3-Clause): large arrays handed to workers as read-only memory maps of files
in a private folder that its owner removes. Here the files are plain ``.npy``, and the folder is the
pool's scratch directory (:mod:`flux_engine.stages._scratch`), so that one swept by the same lock as a
clone's is never left behind by a killed run.

This is a module of its own, not part of :mod:`flux_engine.generator.lifetimes`, which the kernel
packages reach through the dates steps and which may not touch the file system.
"""

from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path
from typing import TYPE_CHECKING, Dict

import numpy as np

from flux_engine.generator import lifetimes

if TYPE_CHECKING:
    from flux_engine.core.seedtree import SeedTreeRoot
    from flux_engine.generator.rows import GeneratorPlan

__all__ = ["adopt", "export"]

#: The files of a table, by the array each holds; the end columns only for a need that has one.
_FILES = (("starts", "starts.npy"), ("has_start", "has_start.npy"))
_END_FILES = (("ends", "ends.npy"), ("has_end", "has_end.npy"))


def export(table: lifetimes.Lifetimes, directory: Path) -> bool:
    """Write *table* into the new directory *directory* as ``.npy`` files; whether it was written.

    The directory is made here, ``0700``, inside a private directory its caller holds
    (:mod:`flux_engine.stages._scratch`), and each file is made new and ``0600``. A directory that
    already exists is left as it is: it is not this call's to remove. A table that cannot be written
    leaves nothing behind.
    """
    try:
        os.mkdir(directory, 0o700)
    except OSError:
        return False
    try:
        for name, file in _FILES + (_END_FILES if table.ends is not None else ()):
            descriptor = os.open(
                directory / file,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            with os.fdopen(descriptor, "wb") as handle:
                np.save(handle, getattr(table, name), allow_pickle=False)
        return True
    except (OSError, ValueError):
        shutil.rmtree(directory, ignore_errors=True)
        return False


def _owned(status: os.stat_result) -> bool:
    """Whether *status* is of something the current user owns (always, where there are no owners)."""
    return not hasattr(os, "getuid") or status.st_uid == os.getuid()


def _mapped(path: Path) -> "np.ndarray":
    """The one-dimensional array in the ``.npy`` file *path*, mapped read-only.

    The file is opened once, without following a link, and everything read of it (its kind, owner, header
    and size) is read from that descriptor, so a name swapped after the open cannot change what is mapped.
    The size must be exactly the header and the values it declares, so that a file cut short after it is
    checked is the only way to a short mapping, which the owner of the directory alone can make.
    """
    # Never blocking, so that a pipe put in the file's place is refused by the check below and not waited for.
    descriptor = os.open(
        path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    )
    with os.fdopen(descriptor, "rb") as handle:
        status = os.fstat(handle.fileno())
        if not stat.S_ISREG(status.st_mode) or not _owned(status):
            raise ValueError("not a plain file of ours")
        version = np.lib.format.read_magic(handle)
        if version == (1, 0):
            shape, fortran, dtype = np.lib.format.read_array_header_1_0(handle)
        elif version == (2, 0):
            shape, fortran, dtype = np.lib.format.read_array_header_2_0(handle)
        else:
            raise ValueError("an unknown .npy version")
        if dtype.hasobject or fortran or len(shape) != 1:
            raise ValueError("not a plain one-dimensional array")
        offset = handle.tell()
        if status.st_size != offset + shape[0] * dtype.itemsize:
            raise ValueError("the file is not the size its header declares")
        return np.memmap(handle, dtype=dtype, mode="r", shape=shape, offset=offset)


def adopt(
    plan: "GeneratorPlan", root: "SeedTreeRoot", need: lifetimes.Need, directory: str
) -> bool:
    """Keep the table :func:`export` wrote in *directory*, mapped, as the table of *need* over *plan*.

    The directory and each file must belong to the current user and be what :func:`export` made; what
    the files hold is then checked by :func:`~flux_engine.generator.lifetimes.adopt`. ``False`` for a
    table not kept, whatever is wrong with it: a table is only a way to be quicker, never a reason to
    stop a run.
    """
    wanted = _FILES + (_END_FILES if need[1] is not None else ())
    arrays: Dict[str, "np.ndarray"] = {}
    try:
        status = Path(directory).lstat()
        if not stat.S_ISDIR(status.st_mode) or not _owned(status):
            return False
        for name, file in wanted:
            arrays[name] = _mapped(Path(directory) / file)
        return lifetimes.adopt(plan, root, need, arrays)
    except Exception:  # noqa: BLE001 - a file numpy cannot read, whatever it raises, is no table
        return False
