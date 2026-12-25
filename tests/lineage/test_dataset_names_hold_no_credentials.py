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
container of an Azure storage URL, which that naming keeps; the workspace of a
OneLake URL is left out with the user information. A location that is no
``scheme://authority`` URL and still holds a credential is not used at all: the
expose is named as one with no location. The check fails closed. One shape that
resembles a credential is named as written: a Hive-style folder named for a time
or a partition whose value is a number or a date (``date_key=20260101``).
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict
from urllib.parse import quote

import pytest

from flux_engine.api.lineage import DatasetRef, LineageEvent, LineageEventType
from flux_engine.lineage.emitter import (
    dataset_for_expose,
    dataset_ref_for_binding,
    holds_credential,
    render_run_event,
)
from tests.cpu_time import least_cpu_seconds

pytestmark = pytest.mark.unit

SECRET = "shelf-secret"
SECOND = "stamp-secret"
#: A container of an Azure storage account, which a namespace keeps before the account.
CONTAINER = "loans"
#: The container that holds an account's static website.
WEBSITE = "$web"
#: A OneLake workspace, which a namespace leaves out as user information.
WORKSPACE = "library-workspace"
#: OneLake's host name, which carries its product's name; its workspace is read as user information.
ONELAKE = "onelake.dfs.fabric.microsoft.com"
#: Container names of letters and digits that a public account keeps, as 0.16.0 did.
MIXED_CONTAINER = "warehouse2024production"
HEX_CONTAINER = "0123456789abcdef0123456789abcdef"
#: Fake keys of the shapes the engine reads, written in pieces so that no scanner reads them as real.
GITHUB_TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
GITLAB_TOKEN = "glpat-" + "AbCdEfGhIjKlMnOpQrSt"
SLACK_TOKEN = "xoxb-" + "1234567890-abcdef"
AWS_KEY_ID = "AKIA" + "IOSFODNN7EXAMPLE"
DATABRICKS_TOKEN = "dapi" + "0123456789abcdef" * 2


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
    "host",
    [
        ONELAKE,
        f"westus-{ONELAKE}",
        f"{'0' * 32}.z00.{ONELAKE.split('.', 1)[1]}",
    ],
)
def test_a_onelake_workspace_is_left_out_with_the_user_information(host: str) -> None:
    """The workspace of a OneLake URL cannot be told from a pasted key, so it is not kept."""
    ref = _named(f"abfss://{WORKSPACE}@{host}/loans.Lakehouse/Files/2026")
    assert ref == DatasetRef(namespace=f"abfss://{host}", name="loans.Lakehouse/Files/2026")


def test_a_user_with_a_password_on_a_onelake_host_is_still_left_out() -> None:
    ref = _named(f"abfss://librarian:{SECRET}@{ONELAKE}/loans")
    assert ref == DatasetRef(namespace=f"abfss://{ONELAKE}", name="loans")
    assert SECRET not in _event_text(ref)


@pytest.mark.parametrize(
    "token", [GITHUB_TOKEN, GITLAB_TOKEN, SLACK_TOKEN, AWS_KEY_ID, DATABRICKS_TOKEN]
)
@pytest.mark.parametrize(
    "host",
    [
        ONELAKE,
        "library.privatelink.dfs.core.windows.net",
        "library.dfs.core.windows.net",
    ],
)
def test_a_pasted_key_in_the_place_of_a_container_is_left_out(token: str, host: str) -> None:
    """``container@account`` places a name before the ``@``; a key there is no container."""
    ref = _named(f"abfss://{token.lower()}@{host}/loans")
    assert ref == DatasetRef(namespace=f"abfss://{host}", name="loans")
    ref = _named(f"abfss://{token}@{host}/loans")
    assert ref == DatasetRef(namespace=f"abfss://{host}", name="loans")
    assert token not in _event_text(ref)


@pytest.mark.parametrize(
    "host",
    [
        "library.privatelink.dfs.core.windows.net",
        "library.privatelink.blob.core.usgovcloudapi.net",
        ONELAKE,
    ],
)
@pytest.mark.parametrize(
    "name",
    [
        CONTAINER,
        SECRET,
        "hunter2",
        "0123456789abcdef0123456789abcdef",
        "12988da5-ffb8-fcff-1675-f1f9ffd85489",
    ],
)
def test_a_name_before_the_at_of_a_host_that_is_no_public_account_is_left_out(
    name: str, host: str
) -> None:
    """A name in that place cannot be told from a pasted key or a password: only a public account keeps it."""
    ref = _named(f"abfss://{name}@{host}/inventory")
    assert ref == DatasetRef(namespace=f"abfss://{host}", name="inventory")
    assert name not in _event_text(ref)


@pytest.mark.parametrize(
    "location",
    [
        # A public account keeps a container name of letters and digits, as 0.16.0 did.
        f"abfss://{MIXED_CONTAINER}@library.dfs.core.windows.net/loans",
        f"abfss://{HEX_CONTAINER}@library.dfs.core.windows.net/loans",
    ],
)
def test_a_container_of_a_public_account_is_named_as_before(location: str) -> None:
    assert _named(location) == dataset_for_expose(
        _contract({"uri": location}), "loans", with_credentials=True
    )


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
        # User information with no password, ending the first segment of a location with no scheme.
        f"{SECRET}@library-account/loans",
        # A password holding a slash, in a location with no scheme.
        f"//librarian:{SECRET}/{SECOND}@db.library.test/loans",
        # A password holding an unencoded slash: no authority can be read from it.
        f"postgresql://librarian:{SECRET}/{SECOND}@db.library.test:5432/loans",
        # A credential-named pair in the host or the path a URL keeps (SQL Server and ODBC style).
        f"sqlserver://db.library.test:1433;user=librarian;password={SECRET}",
        f"sqlserver://db.library.test;password={SECRET}",
        f"https://files.library.test/loans;password={SECRET}",
        f"s3://library-loans/2026;token={SECRET}",
        # A pair named ``key``, or one that names a credential (``access_key``), counts in a path too.
        f"s3://library-loans/key={SECRET}/loans",
        f"s3://library-loans/access_key={SECRET}/loans",
        # A name that ends in ``key`` is a credential's in a path, as in a connection string, unless it
        # names a time or a partition and holds a number.
        f"s3://library-loans/license_key={SECRET}/loans",
        f"s3://library-loans/hmac_key={SECRET}/loans",
        f"library/depot/signing_key={SECRET}/loans",
        f"s3://library-loans/date_key={SECRET}/loans",
        # Oracle's user/password@database, with or without a driver prefix, a client or a service name.
        f"jdbc:oracle:thin:librarian/{SECRET}@db.library.test:1521:loans",
        f"librarian/{SECRET}@loans",
        f"librarian/{SECRET}@//db.library.test:1521/loans",
        f"sqlplus librarian/{SECRET}@loans",
        # user:password@ after a directory, or after a drive, or in a path that starts like a file's.
        f"out/librarian:{SECRET}@db.library.test/loans",
        f"./data/librarian:{SECRET}@db.library.test/loans",
        f"dir/sub/librarian:{SECRET}@db.library.test:5432/loans",
        f"C:\\data\\librarian:{SECRET}@db.library.test\\loans",
        f"file:/data/librarian:{SECRET}@db.library.test",
        # A password holding ``?`` or ``#``, in a location with no scheme.
        f"librarian:{SECRET}?{SECOND}@db.library.test/loans",
        f"librarian:{SECRET}#{SECOND}@db.library.test/loans",
        # A pasted key in a path.
        f"/data/library/{GITHUB_TOKEN}@db.library.test/loans",
        f"s3://library-loans/{GITLAB_TOKEN}/loans",
        # A path with an ``@`` in a directory name cannot be told from a connection string: it fails closed.
        "./out/snapshots@2026/loans.parquet",
        f"/data/librarian/{SECRET}@loans/x.csv",
        f"./librarian/{SECRET}@db.library.test/loans",
        f"/librarian/{SECRET}@//db.library.test:1521/loans",
        f"/librarian/{SECRET}@db.library.test:1521:loans",
        f"C:/librarian/{SECRET}@db.library.test/loans",
        f"~/librarian:{SECRET}/{SECOND}@db.library.test/loans",
        f"./librarian%3A{SECRET}@db.library.test/loans",
        # A partition folder holds a number or a date: a key inside its value, or a letter in it, is refused.
        f"s3://library-loans/date_key=1-{AWS_KEY_ID}/loans",
        f"library/depot/partition_key=1.{GITHUB_TOKEN}/loans",
        f"s3://library-loans/date_key=1-{GITLAB_TOKEN}/loans",
        "s3://library-loans/date_key=2026Q4/loans",
        "s3://library-loans/date_key=" + "1" * 33 + "/loans",
        # A Snowflake stage reference holds an ``@``, so it fails closed, with or without a credential in it.
        "@loans_stage/2026/loans",
        f"@loans_stage/{AWS_KEY_ID}",
        f"@loans_stage/password%3D{SECRET}",
        f"@loans_stage/librarian%3A{SECRET}%40db.library.test",
        f"@%70assword%3D{SECRET}",
        f"@{SECRET}:{SECOND}@db.library.test",
        # A name that ends in ``key`` is a credential's in a connection string.
        f"https://files.library.test/loans;license_key={SECRET}",
        f"host=db.library.test dbname=loans license_key={SECRET}",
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
        # A Hive-style partition folder named for a time or a partition, with a number or a date.
        "s3://library-loans/loan_facts/date_key=20260101/loans",
        "s3://library-loans/partition_key=7/loans",
        "/data/library/date_key=2026-12-14/loans.parquet",
        "data/library/year_key=2026/month_key=12/loans.parquet",
        "s3://library-loans/load_date_key=2026-12-14/loans",
        # A container of a public account.
        f"abfss://{CONTAINER}@library.dfs.core.windows.net/2026",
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


def _name(length: int, unit: str) -> Callable[[], None]:
    """Name three locations that each hold a run of *length* characters, and check that each has a name."""
    run = unit * (length // len(unit))
    locations = (f"s3://library-loans/{run}", f"//{run}", run)

    def named() -> None:
        assert all(dataset_ref_for_binding(location) is not None for location in locations)

    return named


#: The two lengths, and the limit on the ratio of the times. A run eight times as long takes about eight
#: times as long to name, and a rule that scans from every character takes 64 times as long. The limit is a
#: factor of two above the first: with one length twice the other and a limit of 3 it was a factor of 1.5,
#: and the noise of a runner shared with other jobs moved a ratio of 2 past it. A quadratic part that takes
#: 1.4 times as long as the linear one at the longer length is over the limit; before, it had to take twice.
_SHORT, _LONG, _LIMIT = 12_500, 100_000, 16


@pytest.mark.parametrize(
    "unit",
    [
        pytest.param("a", id="letters"),
        pytest.param("1", id="digits"),
        pytest.param("a_", id="letters and underscores"),
        pytest.param("a-", id="letters and hyphens"),
        pytest.param("%20", id="encoded spaces"),
    ],
)
def test_the_time_to_name_a_long_location_grows_in_proportion_to_its_length(unit: str) -> None:
    """A run of scheme characters was scanned from each of its characters: time quadratic in its length."""
    short, long = least_cpu_seconds([_name(length, unit) for length in (_SHORT, _LONG)], rounds=5)
    # The floor keeps a time of zero, from a clock too coarse for the short run, from setting the limit.
    assert long < _LIMIT * max(short, 0.001), (short, long)
    # A backstop that does not depend on the first reading: the scan from every character took 25 s and more.
    assert long < 20.0, long


def _encoded(text: str, times: int = 1) -> str:
    for _ in range(times):
        text = quote(text, safe="/")
    return text


LOGIN = f"librarian:{SECRET}@db.library.test"


@pytest.mark.parametrize("times", [1, 2, 4, 5, 9])
@pytest.mark.parametrize(
    "location",
    [
        "/data/{}/loans",
        "./{}/loans",
        "{}",
        "C:/data/{}/loans",
        "s3://library-loans/{}/loans",
        "https://files.library.test/2026/{}",
    ],
)
@pytest.mark.parametrize("held", [LOGIN, f"password={SECRET}", f";token={SECRET}", GITLAB_TOKEN])
def test_an_encoded_credential_names_the_expose_as_a_written_one_does(
    location: str, held: str, times: int
) -> None:
    ref = _named(location.format(_encoded(held, times)))
    if held == GITLAB_TOKEN:  # nothing in it is encoded, so it is read as written
        assert _encoded(held, times) == held
    assert ref == DatasetRef(namespace="flux", name="loans")
    assert SECRET not in _event_text(ref)


@pytest.mark.parametrize(
    "location",
    [
        "/data/spring%20loans/2026",
        "/data/share%25/loans",
        "library%2Floans",
        "/data/date_key%3D20260101/loans",
        "s3://library-loans/b%C3%BCcher/2026",
        "s3://library-loans/date_key%3D20260101/loans",
        "/data/100%/loans",
        "/data/%zz/loans",
        "/data/a%252Fb/loans",
    ],
)
def test_an_encoded_location_without_a_credential_keeps_its_name(location: str) -> None:
    as_written = dataset_for_expose(_contract({"uri": location}), "loans", with_credentials=True)
    assert _named(location) == as_written
    assert not holds_credential(as_written.name)


@pytest.mark.parametrize("location", ["/data/desk%40north/loans", "s3://loans/desk%40north/2026"])
def test_an_encoded_at_sign_counts_as_a_written_one(location: str) -> None:
    """A folder name with an ``@`` cannot be told from a login, encoded or not."""
    fallback = DatasetRef(namespace="flux", name="loans")
    assert _named(location) == _named(location.replace("%40", "@")) == fallback


def test_the_record_of_an_earlier_plan_is_named_without_the_decoding() -> None:
    for location in (f"/data/{_encoded(LOGIN)}/loans", f"s3://loans/{_encoded(LOGIN)}/2026"):
        contract = _contract({"uri": location})
        earlier = dataset_for_expose(contract, "loans", decoded=False)
        assert earlier == dataset_for_expose(contract, "loans", with_credentials=True)
        assert holds_credential(earlier.name)
    # What the earlier rule found itself is still left out.
    pair = _contract({"uri": f"https://files.library.test/loans%3Bpassword%3D{SECRET}"})
    assert dataset_for_expose(pair, "loans", decoded=False) == dataset_for_expose(pair, "loans")
