# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Text columns written by a pinned Faker: the ``text`` key (ADR 0030 section 5).

A string column with no published levels has no plausible values. A Simulation lists such a column
under the top-level ``text`` key of its namespace, with one of the engine's text formatters and an
exact share per locale:

.. code-block:: yaml

    extensions:
      com.agentics.flux/1:
        text:
          faker: "40.54.0"
          columns:
            subscriber:
              full_name: {formatter: name, locales: {en_GB: "0.7", de_DE: "0.3"}}

**The pin.** ``faker`` is the exact Faker version the bundle was written for: Faker's values change
between patch releases. It is a declaration, so ``inputDigest`` covers it, and
:func:`bound_into_h` binds it into the ``H`` of each emit that lists a column. ``G`` leaves the
member out, since no committed statistic depends on it.

**The table.** :data:`FORMATTERS`, :data:`LOCALES` and what :func:`allowed_locales` leaves out are
``text/1``: formatters that take no argument, read neither the clock nor the module-level
``random``, and return the same string for the same draws in any process. It was made by running
each pair of Faker 40.54.0, and ``tests/generator/test_text_table.py`` runs each pair again.

Faker (MIT) is an optional dependency. Nothing here imports it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction
from typing import Any, Dict, FrozenSet, Mapping, Optional, Sequence, Tuple

from flux_engine.core.canonical import nfc
from flux_engine.core.errors import ErrorCode, FluxError
from flux_engine.seam.contract import CompiledExpose
from flux_engine.seam.identifiers import _named, _share, _share_text

__all__ = [
    "FORMATTERS",
    "LOCALES",
    "TEXT_KEY",
    "TextBlock",
    "TextColumn",
    "allowed_locales",
    "bound_into_h",
    "read_text_block",
    "text_columns_bound",
    "text_columns_of",
    "with_text_columns",
]

#: The top-level key of the namespace that lists text columns, and the member ``H`` gains.
TEXT_KEY = "text"

#: The Faker formatters a text column may name.
FORMATTERS: Tuple[str, ...] = (
    "name",
    "first_name",
    "last_name",
    "prefix",
    "suffix",
    "company",
    "company_suffix",
    "job",
    "catch_phrase",
    "bs",
    "street_address",
    "street_name",
    "building_number",
    "city",
    "postcode",
    "country",
    "address",
    "phone_number",
    "safe_email",
    "user_name",
    "url",
    "word",
    "sentence",
    "paragraph",
    "text",
)

#: The locales of Faker 40.54.0, sorted.
LOCALES: Tuple[str, ...] = tuple(
    (
        "am_ET ar_AA ar_AE ar_BH ar_DZ ar_EG ar_JO ar_PS ar_SA az_AZ bg_BG bn_BD bs_BA "
        "cs_CZ da_DK de de_AT de_CH de_DE de_LI de_LU dk_DK el_CY el_GR en en_AU en_BD "
        "en_CA en_GB en_IE en_IN en_KE en_MS en_NG en_NZ en_PH en_PK en_TH en_US es es_AR "
        "es_CA es_CL es_CO es_ES es_MX et_EE fa_IR fi_FI fil_PH fr_BE fr_CA fr_CH fr_DZ "
        "fr_FR fr_QC ga_IE gu_IN ha_NG he_IL hi_IN hr_HR hu_HU hy_AM id_ID ig_NG is_IS "
        "it_CH it_IT ja_JP ka_GE ko_KR la lb_LU lt_LT lv_LV mk_MK mr_IN mt_MT ne_NP ng_NG "
        "nl_BE nl_NL no_NO or_IN pl_PL pt_BR pt_PT ro_RO ru_RU si_LK sk_SK sl_SI sq_AL "
        "sr_BA sv_SE sw ta_IN th th_TH tl_PH tr_TR tw_GH uk_UA uz_UZ vi_VN yo_NG zh_CN "
        "zh_TW zu_ZA"
    ).split()
)

#: The locales Faker's own ``es_CL`` and Philippine providers draw with ``sample`` or ``uniform``.
_NO_COMPANY = "en_PH es_CL fil_PH tl_PH"
_NO_USER = "az_AZ bg_BG mk_MK ru_RU"

#: The locales each formatter leaves out: ``sample`` or ``uniform`` is called, which the engine's
#: random source refuses; ``phone_number`` does not exist; every ``prefix`` or ``suffix`` is empty;
#: and ``city`` under ``it_IT`` moves with ``PYTHONHASHSEED``.
_LEFT_OUT: Mapping[str, FrozenSet[str]] = {
    formatter: frozenset(locales.split())
    for formatter, locales in {
        "name": "es_CL",
        "company": _NO_COMPANY,
        "url": _NO_COMPANY,
        "safe_email": _NO_USER,
        "user_name": _NO_USER,
        "phone_number": "en_PH fil_PH tl_PH",
        "city": "it_IT",
        "prefix": (
            "ar_DZ de_LI de_LU el_GR en_IN en_NZ en_PK fr_BE fr_CA fr_CH fr_DZ fr_QC "
            "he_IL hr_HR hy_AM is_IS ja_JP ka_GE ko_KR lt_LT lv_LV nl_BE nl_NL ro_RO "
            "si_LK sl_SI sv_SE ta_IN uz_UZ zh_CN zh_TW"
        ),
        "suffix": (
            "ar_AA ar_DZ ar_PS ar_SA az_AZ bg_BG da_DK de_AT de_CH de_LI de_LU el_GR "
            "en_GB en_IE en_IN en_KE en_NG en_NZ en_PK en_TH es es_AR es_CA es_CL es_CO "
            "es_ES es_MX fa_IR fr_BE fr_CA fr_CH fr_DZ fr_FR fr_QC ga_IE gu_IN ha_NG "
            "he_IL hr_HR hu_HU hy_AM ig_NG is_IS it_IT ja_JP ka_GE ko_KR lt_LT lv_LV "
            "mk_MK ne_NP nl_BE nl_NL no_NO or_IN pl_PL pt_BR pt_PT ro_RO ru_RU si_LK "
            "sl_SI sv_SE sw ta_IN tr_TR tw_GH uk_UA uz_UZ vi_VN yo_NG zh_CN zh_TW zu_ZA"
        ),
    }.items()
}

_VERSION = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}")
_LONGEST_VERSION = 20
_BLOCK_KEYS = frozenset({"faker", "columns"})
_ENTRY_KEYS = frozenset({"formatter", "locales"})


@dataclass(frozen=True)
class TextColumn:
    """How one column's text is written: the pinned Faker, its formatter and each locale's share."""

    faker: str
    formatter: str
    #: Each locale with its share, sorted by locale; the shares add up to one.
    locales: Tuple[Tuple[str, Decimal], ...]

    def as_document(self) -> Dict[str, Any]:
        """The formatter and the locales as the entry for ``H`` and the plan's document hold them.

        Each share is written without trailing zeros, so ``0.5`` and ``0.50`` are one declaration.
        """
        return {
            "formatter": self.formatter,
            "locales": {name: _share_text(Fraction(share)) for name, share in self.locales},
        }


@dataclass(frozen=True)
class TextBlock:
    """A Simulation's ``text`` block: the pin, and each emit's listed columns as they are written."""

    faker: str
    columns: Mapping[str, Mapping[str, Any]]


def allowed_locales(formatter: str) -> Tuple[str, ...]:
    """The locales the table allows for *formatter*, sorted."""
    left_out = _LEFT_OUT.get(formatter, frozenset())
    return tuple(locale for locale in LOCALES if locale not in left_out)


def _unknown_key(raw: Mapping[Any, Any], known: FrozenSet[str], at: str, code: ErrorCode) -> None:
    for key in raw:
        if key not in known:
            raise FluxError(
                code, f"{at} declares {_named(key)}; it carries {' and '.join(sorted(known))}"
            )


def _listed_columns(listed: Any, at: str, code: ErrorCode) -> Dict[str, Any]:
    if not isinstance(listed, Mapping) or not listed:
        raise FluxError(code, f"{at} is a mapping of one column or more to their entries")
    columns: Dict[str, Any] = {}
    for column, raw in listed.items():
        name = nfc(str(column))
        if name in columns:
            raise FluxError(code, f"{at} lists the column {_named(name)} twice")
        columns[name] = raw
    return columns


def read_text_block(block: Any, *, emits: FrozenSet[str], where: str, code: ErrorCode) -> TextBlock:
    """A ``text`` block with its emits and columns in NFC, or a refusal (*code*).

    The shape alone: an entry is read where the contract is known (:func:`text_columns_of`).
    """
    if not isinstance(block, Mapping):
        raise FluxError(code, f"{where} is a mapping of faker and columns")
    _unknown_key(block, _BLOCK_KEYS, where, code)
    pin = block.get("faker")
    if not isinstance(pin, str) or len(pin) > _LONGEST_VERSION or not _VERSION.fullmatch(pin):
        raise FluxError(
            code, f'{where}.faker is the exact version of Faker, quoted, such as "40.54.0"'
        )
    declared = block.get("columns")
    if not isinstance(declared, Mapping) or not declared:
        raise FluxError(code, f"{where}.columns is a mapping of exposeIds to their text columns")
    found: Dict[str, Dict[str, Any]] = {}
    for emit, listed in declared.items():
        name = nfc(str(emit))
        at = f"{where}.columns[{_named(name)}]"
        if name not in emits:
            raise FluxError(code, f"{at} names an expose this Simulation does not emit")
        if name in found:
            raise FluxError(code, f"{at} is listed twice")
        found[name] = _listed_columns(listed, at, code)
    return TextBlock(pin, found)


def _formatter(raw: Any, at: str, code: ErrorCode) -> str:
    if not isinstance(raw, str) or raw not in FORMATTERS:
        named = f", not {_named(raw)}" if isinstance(raw, str) else ""
        raise FluxError(code, f"{at}.formatter is one of {', '.join(FORMATTERS)}{named}")
    return raw


def _locales(raw: Any, formatter: str, at: str, code: ErrorCode) -> Tuple[Tuple[str, Decimal], ...]:
    if not isinstance(raw, Mapping) or not raw:
        raise FluxError(code, f"{at}.locales is a mapping of one locale or more to their shares")
    if len(raw) > len(LOCALES):  # by its length alone, before anything reads it
        raise FluxError(code, f"{at}.locales lists more than the {len(LOCALES)} locales there are")
    allowed = frozenset(allowed_locales(formatter))
    for locale in raw:
        if locale not in allowed:
            known = "is not generated by it" if locale in LOCALES else "is no locale of the table"
            raise FluxError(
                code, f"{at}.locales names {_named(locale)}, which {known} (formatter {formatter})"
            )
    shares = {name: _share(raw[name], f"{at}.locales[{_named(name)}]", code) for name in raw}
    if sum(shares.values()) != 1:
        raise FluxError(code, f"{at}.locales do not add up to exactly 1")
    return tuple((name, Decimal(_share_text(shares[name]))) for name in sorted(shares))


def _entry(raw: Any, pin: str, at: str, code: ErrorCode) -> TextColumn:
    if not isinstance(raw, Mapping):
        raise FluxError(code, f"{at} is a mapping of formatter and locales")
    _unknown_key(raw, _ENTRY_KEYS, at, code)
    formatter = _formatter(raw.get("formatter"), at, code)
    return TextColumn(pin, formatter, _locales(raw.get("locales"), formatter, at, code))


def _declared_columns(expose: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    """Each column a contract's *expose* declares, by its name in NFC."""
    contract = expose.get("contract")
    schema = contract.get("schema") if isinstance(contract, Mapping) else None
    return {
        nfc(str(column.get("name"))): column
        for column in (schema if isinstance(schema, Sequence) else ())
        if isinstance(column, Mapping)
    }


def _refuse_rules(declared: Mapping[str, Any], at: str, code: ErrorCode) -> None:
    """Refuse a column whose contract holds its values to a rule no text cell is checked against."""
    rules = declared.get("validationRules")
    if not rules:
        return
    first = rules[0] if isinstance(rules, list) else rules
    kind = first.get("type") if isinstance(first, Mapping) else None
    raise FluxError(
        code,
        f"{at}: the contract holds the column to a {_named(kind)} rule under validationRules, "
        "which the engine does not check a text against; declare the column's levels instead",
    )


def text_columns_of(
    block: Optional[TextBlock],
    expose_id: str,
    expose: Mapping[str, Any],
    *,
    where: str,
    code: ErrorCode,
) -> Dict[str, TextColumn]:
    """The text columns *block* lists for one emit, read against its contract's *expose*.

    Refused: a column the expose does not declare, one its contract holds to ``validationRules``, a
    formatter or a locale outside the table, and shares that do not add up to one.
    """
    listed = {} if block is None else block.columns.get(nfc(expose_id), {})
    if block is None or not listed:
        return {}
    declared = _declared_columns(expose)
    found: Dict[str, TextColumn] = {}
    for column in sorted(listed):
        at = f"{where}.columns[{_named(nfc(expose_id))}][{_named(column)}]"
        if column not in declared:
            raise FluxError(code, f"{at} is no column of the expose")
        _refuse_rules(declared[column], at, code)
        found[column] = _entry(listed[column], block.faker, at, code)
    return found


def bound_into_h(columns: Mapping[str, TextColumn]) -> Optional[Dict[str, Any]]:
    """The member an emit's entry for ``H`` gains, or ``None`` when it lists no column."""
    if not columns:
        return None
    (pin,) = {column.faker for column in columns.values()}
    return {
        "faker": pin,
        "columns": {name: column.as_document() for name, column in sorted(columns.items())},
    }


def text_columns_bound(extension: Optional[Mapping[str, Any]]) -> Dict[str, TextColumn]:
    """The text columns an emit's bound extension holds (the member :func:`bound_into_h` made)."""
    member = (extension or {}).get(TEXT_KEY)
    if member is None:
        return {}
    return {
        name: TextColumn(
            member["faker"],
            entry["formatter"],
            tuple((locale, Decimal(share)) for locale, share in entry["locales"].items()),
        )
        for name, entry in member["columns"].items()
    }


def with_text_columns(
    compiled: CompiledExpose, columns: Mapping[str, TextColumn]
) -> CompiledExpose:
    """*compiled* with each column of *columns* marked with how it is written."""
    if not columns:
        return compiled
    return replace(
        compiled,
        columns=tuple(
            replace(column, text=columns.get(column.name)) for column in compiled.columns
        ),
    )
