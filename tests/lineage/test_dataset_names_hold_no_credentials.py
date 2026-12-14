# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A lineage dataset name never holds a credential that a binding location carries.

OpenLineage names a dataset by a namespace, the physical location
(``postgres://{host}:{port}``, ``s3://{bucket}``), and a name under it. A
FLUID binding location may carry user information or a credential-named query
value, and the dataset name is written into every run event (the NDJSON on disk
and any HTTP receiver) and into ``column-provenance.json``. The user
information is dropped, as OpenLineage's naming leaves it out, except the
container of an Azure storage URL, which that naming keeps. A location that
is no ``scheme://authority`` URL and still holds a credential is not used at
all: the expose is named as one with no location.
"""

from __future__ import annotations

import json
from typing import Any, Dict

import pytest

from flux_engine.api.lineage import DatasetRef, LineageEvent, LineageEventType
from flux_engine.lineage.emitter import (
    dataset_for_expose,
    dataset_ref_for_binding,
    render_run_event,
)

pytestmark = pytest.mark.unit

SECRET = "shelf-secret"
SECOND = "stamp-secret"
#: A container of an Azure storage account, which a namespace keeps before the account.
CONTAINER = "loans"
#: The container that holds an account's static website.
WEBSITE = "$web"


def _contract(location: Any) -> Dict[str, Any]:
    return {"exposes": [{"exposeId": "loans", "binding": {"location": location}}]}


def _named(location: str) -> DatasetRef:
    return dataset_for_expose(_contract({"uri": location}), "loans")


def _event_text(ref: DatasetRef) -> str:
    event = LineageEvent(
        event_type=LineageEventType.COMPLETE,
        event_time="2026-12-14T00:00:00.000Z",
        run_id="00000000-0000-5000-8000-000000000000",
        job_namespace="flux://library",
        job_name="library",
        outputs=(ref,),
    )
    return json.dumps(render_run_event(event))


@pytest.mark.parametrize(
    ("location", "namespace", "name"),
    [
        (
            f"postgresql://librarian:{SECRET}@db.library.test:5432/loans/account",
            "postgresql://db.library.test:5432",
            "loans/account",
        ),
        (
            f"postgresql://librarian:{SECRET}@db.library.test/loans",
            "postgresql://db.library.test",
            "loans",
        ),
        # A password that holds an unencoded at sign: the user information ends at the last one.
        (
            f"postgresql://librarian:{SECRET}@{SECOND}@db.library.test:5432/loans",
            "postgresql://db.library.test:5432",
            "loans",
        ),
        # User information with no password is still left out of the namespace.
        (
            f"postgresql://{SECRET}@db.library.test:5432/loans",
            "postgresql://db.library.test:5432",
            "loans",
        ),
        # No path: the name is the host, never the user information.
        (
            f"kafka://librarian:{SECRET}@broker.library.test:9092",
            "kafka://broker.library.test:9092",
            "broker.library.test:9092",
        ),
        # A credential in the query or the fragment: neither is ever part of the name.
        (
            f"s3://library-loans/2026/loans?X-Amz-Signature={SECRET}&X-Amz-Credential={SECOND}",
            "s3://library-loans",
            "2026/loans",
        ),
        (
            f"postgresql://db.library.test:5432/loans?password={SECRET}#access_token={SECOND}",
            "postgresql://db.library.test:5432",
            "loans",
        ),
        # Azure storage keeps a password-free container, as OpenLineage names an ABFSS dataset.
        (
            f"abfss://librarian:{SECRET}@library.dfs.core.windows.net/loans",
            "abfss://library.dfs.core.windows.net",
            "loans",
        ),
        # A container-shaped user on a host that is no Azure storage account is user information.
        (
            f"abfss://{SECRET}@library.example.test/loans",
            "abfss://library.example.test",
            "loans",
        ),
    ],
)
def test_a_url_location_is_named_without_its_user_information(
    location: str, namespace: str, name: str
) -> None:
    ref = _named(location)
    assert (ref.namespace, ref.name) == (namespace, name)
    text = _event_text(ref)
    assert SECRET not in text
    assert SECOND not in text
    assert "librarian" not in text


@pytest.mark.parametrize(
    ("location", "namespace"),
    [
        (
            f"abfss://{CONTAINER}@library.dfs.core.windows.net/2026",
            f"abfss://{CONTAINER}@library.dfs.core.windows.net",
        ),
        (
            f"abfs://{CONTAINER}@library.dfs.core.windows.net/2026",
            f"abfs://{CONTAINER}@library.dfs.core.windows.net",
        ),
        (
            f"wasbs://{CONTAINER}@library.blob.core.windows.net/2026",
            f"wasbs://{CONTAINER}@library.blob.core.windows.net",
        ),
        (
            f"abfss://{CONTAINER}@library.dfs.core.chinacloudapi.cn/2026",
            f"abfss://{CONTAINER}@library.dfs.core.chinacloudapi.cn",
        ),
        (
            f"wasbs://{WEBSITE}@library.blob.core.windows.net/2026",
            f"wasbs://{WEBSITE}@library.blob.core.windows.net",
        ),
    ],
)
def test_an_azure_container_stays_in_the_namespace(location: str, namespace: str) -> None:
    assert _named(location) == DatasetRef(namespace=namespace, name="2026")


@pytest.mark.parametrize(
    "location",
    [
        f"jdbc:postgresql://librarian:{SECRET}@db.library.test:5432/loans",
        f"jdbc:postgresql://db.library.test:5432/loans?user=librarian&password={SECRET}",
        f"jdbc:postgresql://{SECRET}@db.library.test:5432/loans",
        f"//librarian:{SECRET}@db.library.test/loans",
        f"//{SECRET}@db.library.test/loans",
        f"host=db.library.test dbname=loans user=librarian password={SECRET}",
        f"Server=db.library.test;Database=loans;Uid=librarian;Pwd={SECRET}",
        f"librarian:{SECRET}@library-account/loans/account",
        # A password holding an unencoded slash: no authority can be read from it.
        f"postgresql://librarian:{SECRET}/{SECOND}@db.library.test:5432/loans",
        # A credential-named pair in the host or the path a URL keeps (SQL Server and ODBC style).
        f"sqlserver://db.library.test:1433;user=librarian;password={SECRET}",
        f"sqlserver://db.library.test;password={SECRET}",
        f"https://files.library.test/loans;password={SECRET}",
        f"s3://library-loans/2026;token={SECRET}",
        # A pasted key in the path a URL keeps.
        "https://files.library.test/AKIAIOSFODNN7EXAMPLE/loans",
        # A percent-encoded pair in the path a URL keeps.
        f"https://files.library.test/loans%3Bpassword%3D{SECRET}",
        # A password holding ``#`` or ``?`` ends the authority before its ``@``.
        f"postgresql://librarian:{SECRET}#{SECOND}@db.library.test:5432/loans",
        f"postgresql://librarian:{SECRET}?{SECOND}@db.library.test:5432/loans",
    ],
)
def test_a_location_that_holds_a_credential_it_cannot_drop_is_not_used(location: str) -> None:
    ref = _named(location)
    assert ref == DatasetRef(namespace="flux", name="loans")
    assert SECRET not in _event_text(ref)


@pytest.mark.parametrize(
    "location",
    [
        "snowflake://acme-wh/gold.loans",
        "s3://library-loans/2026/loans",
        "postgresql://db.library.test:5432/loans",
        "jdbc:postgresql://db.library.test:5432/loans",
        "loans_table",
        "host=db.library.test dbname=loans",
        "sqlserver://db.library.test:1433;databaseName=loans",
        "s3://library-loans/dt=2026-12-14/loans",
    ],
)
def test_a_location_without_a_credential_is_named_as_before(location: str) -> None:
    assert _named(location) == dataset_for_expose(
        _contract({"uri": location}), "loans", with_credentials=True
    )


@pytest.mark.parametrize(
    "location",
    [
        {"connection": {"password": SECRET}},
        {"hosts": [f"librarian:{SECRET}"]},
        {"password": SECRET, "database": "loans"},
        {"access_token": SECRET, "path": "loans"},
    ],
)
def test_a_location_that_is_no_text_or_is_keyed_by_a_credential_is_not_used(
    location: Dict[str, Any],
) -> None:
    ref = dataset_for_expose(_contract(location), "loans")
    assert ref == DatasetRef(namespace="flux", name="loans")
    assert SECRET not in _event_text(ref)


def test_the_name_a_recorded_plan_was_made_with_keeps_the_user_information() -> None:
    location = f"postgresql://librarian:{SECRET}@db.library.test:5432/loans"
    recorded = dataset_for_expose(_contract({"uri": location}), "loans", with_credentials=True)
    assert recorded == DatasetRef(
        namespace=f"postgresql://librarian:{SECRET}@db.library.test:5432", name="loans"
    )


def test_the_binding_helper_names_no_dataset_for_a_location_it_cannot_clean() -> None:
    assert dataset_ref_for_binding(f"//librarian:{SECRET}@db.library.test/loans") is None
    assert dataset_ref_for_binding("loans_table") == DatasetRef(
        namespace="flux", name="loans_table"
    )
