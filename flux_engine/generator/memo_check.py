# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A check that each memo's key holds everything its value is built from.

A memo on the generation path keeps a value under a key, and a later lookup with an equal key takes
the kept value instead of building it again. That is right only when the key holds every input the
build reads: a key that leaves one out serves one plan's value to another. ``FLUX_CHECK_MEMOS`` set
to any non-empty value makes every hit build the value again and compare the two; a difference
stops the run with :class:`MemoKeyMismatch`, which names the memo and the first place the two
values differ.

The check only reads and compares. It writes no memo, draws from no stream a run's bytes depend on,
and no plan, digest, receipt or summary records whether it was on, so a run gives the same bytes
either way. It is off by default because it builds each kept value twice.

The generator reads no environment: the kernel packages that import it may not (the import
contract in ``pyproject.toml``). The pipeline reads the variable once, when it is first imported,
and sets the switch with :func:`check_memos`; a worker process is handed the parent's switch as it
starts.

The pattern is the consistency check of s2n-quic-core's ``Memo`` (Apache-2.0), which builds a
memoised value again on a hit and asserts the two are equal.
"""

from __future__ import annotations

from dataclasses import fields, is_dataclass
from decimal import Decimal
from enum import Enum
from math import copysign
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import numpy as np

#: The environment variable that turns the check on.
ENV_VAR = "FLUX_CHECK_MEMOS"
#: Whether a memo hit builds its value again and compares (:func:`check_memos` sets it).
CHECKING = False


def check_memos(on: bool) -> None:
    """Turn the check on or off for this process."""
    global CHECKING
    CHECKING = on


#: The hits checked once for their callers (:func:`check_hit`), and how many are kept.
_ONCE: Dict[Tuple[Any, ...], Tuple[Any, ...]] = {}
_ONCE_KEPT = 4096
#: The types a flat sequence of plain values may hold, compared all at once.
_PLAIN = (int, str, bytes, bool, type(None))


def clear_once() -> None:
    """Forget the hits checked once, so a run holds none of the last run's objects."""
    _ONCE.clear()


class MemoKeyMismatch(RuntimeError):
    """A memo kept a value that its key does not determine: a defect in the engine, not the input."""


def check_hit(
    memo: str, kept: Any, rebuild: Callable[[], Any], *, once_for: Tuple[Any, ...] = ()
) -> None:
    """When the check is on, build *kept* again with *rebuild* and refuse if the two differ.

    *memo* names the memo in the error. Call it on a hit only; a miss has just built the value.
    A caller that looks the memo up once per row passes *once_for*, the objects that hold every
    input of its build (its reader and the relationship it picks for): the hit is then checked once
    for them, not once per row. Two callers that differ in an input differ in those objects.
    """
    if not CHECKING:
        return
    if once_for:
        mark = (memo, *(id(part) for part in once_for))
        if mark in _ONCE:
            return
        if len(_ONCE) >= _ONCE_KEPT:
            _ONCE.clear()
        # Held, so no other object takes these identities while the mark stands.
        _ONCE[mark] = once_for
    where = first_difference(kept, rebuild())
    if where is not None:
        raise MemoKeyMismatch(
            f"the {memo} memo kept a value its key does not determine: building it again "
            f"gives a different {where}. Each memo's key must hold every input its build reads; "
            f"this run was made with {ENV_VAR} set, which builds every kept value again to find this"
        )


def first_difference(kept: Any, built: Any, path: str = "value") -> Optional[str]:
    """Where *built* first differs from *kept*, as a path from ``value``; ``None`` when they agree.

    Arrays compare by dtype, shape and bytes (a not-a-number equal to any other); dataclasses field by field; mappings by their keys
    and then each value; tuples and lists item by item; any other object with attributes by its
    public attributes, from ``__dict__`` and ``__slots__``, unless its type defines ``__eq__``; an
    enum member, a value whose type defines ``__eq__`` and everything else with ``==``, a float by
    its sign too, a not-a-number equal to itself. A field or attribute
    whose name starts with an underscore, or a field declared with ``compare=False``, is a cache a
    later read fills, and is not compared. An object with a ``digest()`` method, such as a plan the
    value holds, is an input and compares by its digest.
    """
    return _walk(kept, built, path, {})


#: The pairs a walk has compared, by their identities, holding both so neither is freed.
_Seen = Dict[Tuple[int, int], Tuple[Any, Any]]


def _walk(kept: Any, built: Any, path: str, seen: _Seen) -> Optional[str]:
    if kept is built:
        return None
    if type(kept) is not type(built):
        return f"{path} (type)"
    pair = (id(kept), id(built))
    if pair in seen:
        return None
    # The pair stays referenced until the walk ends, so no object made during the walk (a
    # digest, a list of an array's items) frees an address a later pair could take.
    seen[pair] = (kept, built)
    if isinstance(kept, np.ndarray):
        return _arrays(kept, built, path, seen)
    if callable(getattr(kept, "digest", None)):
        # A plan the value holds is an input, known by its digest: what the key already holds.
        return _walk(kept.digest(), built.digest(), f"{path}.digest()", seen)
    if is_dataclass(kept) and not isinstance(kept, type):
        for field in fields(kept):
            if field.name.startswith("_") or not field.compare:
                continue
            found = _walk(
                getattr(kept, field.name), getattr(built, field.name), f"{path}.{field.name}", seen
            )
            if found is not None:
                return found
        return None
    if isinstance(kept, Mapping):
        if set(kept) != set(built):
            return f"{path} (keys)"
        if list(kept) != list(built):
            return f"{path} (key order)"
        for index, key in enumerate(kept):
            # The key's place and type, never its value: a key can hold data from the input.
            where = f"{path}[key #{index}: {type(key).__name__}]"
            found = _walk(kept[key], built[key], where, seen)
            if found is not None:
                return found
        return None
    if isinstance(kept, (tuple, list)):
        if len(kept) != len(built):
            return f"{path} (length)"
        if _plain(kept) and _plain(built):
            for index, (one, other) in enumerate(zip(kept, built, strict=True)):
                if type(one) is not type(other) or one != other:
                    return f"{path}[{index}]"
            return None
        for index, (one, other) in enumerate(zip(kept, built, strict=True)):
            found = _walk(one, other, f"{path}[{index}]", seen)
            if found is not None:
                return found
        return None
    if isinstance(kept, Enum):
        return None if kept == built else path
    if isinstance(kept, Decimal):
        # 1.0 and 1.00 are equal and write different text: the sign, digits and exponent count.
        return None if kept.as_tuple() == built.as_tuple() else path
    if isinstance(kept, (float, np.floating)):
        if kept != kept and built != built:
            return None
        return None if kept == built and copysign(1.0, kept) == copysign(1.0, built) else path
    if type(kept).__eq__ is not object.__eq__:
        # A type that says what equal means (a fraction, a decimal, a date) is taken at its word.
        return None if kept == built else path
    public = _public_attributes(kept)
    if public is not None and not callable(kept):
        if public != _public_attributes(built):
            return f"{path} (attributes)"
        for name in public:
            found = _walk(getattr(kept, name), getattr(built, name), f"{path}.{name}", seen)
            if found is not None:
                return found
        return None
    if kept == built or (kept != kept and built != built):
        return None
    return path


def _plain(values: Any) -> bool:
    """Whether *values* holds plain values only, which ``==`` compares item by item in one pass."""
    return all(type(value) in _PLAIN for value in values)


def _public_attributes(value: Any) -> Optional[List[str]]:
    """The public attribute names of a plain object, from ``__dict__`` and ``__slots__``; ``None``
    for a value that has neither (a number, a string, a scalar of a library type)."""
    names = {name for name in getattr(value, "__dict__", {})}
    slotted = False
    for klass in type(value).__mro__:
        slots = klass.__dict__.get("__slots__", ())
        slots = (slots,) if isinstance(slots, str) else slots
        for name in slots:
            slotted = True
            if hasattr(value, name):
                names.add(name)
    if not names and not slotted and not hasattr(value, "__dict__"):
        return None
    return sorted(name for name in names if not name.startswith("_"))


def _arrays(kept: np.ndarray, built: np.ndarray, path: str, seen: _Seen) -> Optional[str]:
    if kept.dtype != built.dtype:
        return f"{path} (dtype)"
    if kept.shape != built.shape:
        return f"{path} (shape)"
    if kept.dtype.hasobject:
        return _walk(kept.tolist(), built.tolist(), path, seen)
    if np.ascontiguousarray(kept).tobytes() == np.ascontiguousarray(built).tobytes():
        return None
    # Not the same bytes: still the same values when only the payload of a not-a-number differs.
    if (
        kept.dtype.kind in "fc"
        and np.array_equal(kept, built, equal_nan=True)
        and np.array_equal(np.signbit(np.real(kept)), np.signbit(np.real(built)))
        and np.array_equal(np.signbit(np.imag(kept)), np.signbit(np.imag(built)))
    ):
        return None
    return path
