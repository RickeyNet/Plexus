"""AWS and Azure alert feeds: the normalisation (``netcontrol.integrations.
aws.alerts``, ``netcontrol.integrations.azure.alerts``, shared helpers in
``netcontrol.integrations.cloud_alerts``), the current-state additions of
the shared pipeline (``netcontrol.routes.vendor_alerts``: complete scopes,
undetermined keys, notes, parts, per-provider defaults) and the two
providers (``netcontrol.routes.aws_alerts``, ``netcontrol.routes.azure_alerts``).

Built from the invented answers in ``aws.sample`` and ``azure.sample``;
boto3, azure-identity and the network are replaced by fakes, so the tests
run without the cloud SDKs.
"""

from __future__ import annotations

import httpx
import netcontrol.routes.aws_alerts as aws_routes
import netcontrol.routes.azure_alerts as azure_routes
import netcontrol.routes.topology_availability as tracking
import netcontrol.routes.vendor_alerts as feeds
import pytest
import routes.database as db_module
import routes.db.monitoring as db_monitoring
from netcontrol.integrations import cloud_alerts
from netcontrol.integrations.aws import alerts as aws, sample as aws_sample
from netcontrol.integrations.azure import alerts as azure, sample as azure_sample
from netcontrol.routes.meraki_topology import AWS_ORG_REF, AZURE_ORG_REF

from test_meraki_topology import _CsrfClient, api  # noqa: F401 - the fixture is used by name

R1, R2 = "us-east-1", "us-west-2"
INSTANCE = aws_sample.ALERT_INSTANCE
NOW = "2026-11-20 09:00:00"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setattr(feeds, "_CONFIG", {})
    monkeypatch.setattr(feeds, "_LAST_CYCLE", {})


@pytest.fixture
def notifications(monkeypatch):
    events: list[dict] = []

    async def _capture(event: dict) -> None:
        events.append(event)

    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _capture)
    # An alert no host matched is a monitoring alert with no host (MC-07): its
    # notification goes through the alert-created hook.
    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _capture)
    return events


def _tracked(*entities: tuple[str, str, str]) -> dict[str, dict]:
    return cloud_alerts.entity_index(
        [{"entity_type": t, "entity_id": i, "name": n, "site": "vpc-0example"} for t, i, n in entities]
    )


# ── Shared helpers ───────────────────────────────────────────────────────────


def test_times_keys_and_detail_are_bounded():
    assert cloud_alerts.utc_text("2026-11-20T09:00:00.1234567+01:00") == "2026-11-20 08:00:00"
    assert cloud_alerts.utc_text("2026-11-20T08:00:00Z") == "2026-11-20 08:00:00"
    assert cloud_alerts.utc_text("") == "" and cloud_alerts.utc_text("soon") == ""
    assert cloud_alerts.scope_prefix("aws", 7, "cloudwatch", R1) == "aws:7:cloudwatch:us-east-1:"
    long_id = "x" * 400
    assert cloud_alerts.key_part("short") == "short"
    assert cloud_alerts.key_part(long_id).startswith("h:") and len(cloud_alerts.key_part(long_id)) == 42
    detail = cloud_alerts.bounded_detail({"a": "y" * 1000, "b": "", "c": list(range(50)), "d": 3})
    assert len(detail["a"]) == cloud_alerts.MAX_DETAIL_VALUE and "b" not in detail
    assert len(detail["c"]) == cloud_alerts.MAX_DETAIL_ITEMS and detail["d"] == 3


def test_absent_keys_only_within_complete_scopes():
    stored = ["aws:1:cloudwatch:us-east-1:a", "aws:1:cloudwatch:us-east-1:b", "aws:1:cloudwatch:us-west-2:c"]
    assert feeds.absent_keys(stored, ["aws:1:cloudwatch:us-east-1:"], {"aws:1:cloudwatch:us-east-1:a"}) == [
        "aws:1:cloudwatch:us-east-1:b"
    ]
    assert feeds.absent_keys(stored, [], set()) == [] and feeds.absent_keys(stored, [""], set()) == []


# ── AWS normalisation ────────────────────────────────────────────────────────


def test_cloudwatch_alarms_map_to_alerts_with_their_entity():
    index = _tracked(("device", f"i:{INSTANCE}", "web-01"))
    answer = aws_sample.describe_alarms(
        [
            aws_sample.metric_alarm(),
            aws_sample.metric_alarm("db-latency", state="OK"),
            aws_sample.metric_alarm("Disk CRITICAL", instance=aws_sample.ALERT_OTHER_INSTANCE, description=""),
        ],
        [aws_sample.composite_alarm()],
    )
    cpu, disk, composite = aws.alarm_events(4, "Example AWS", R1, answer, index)
    assert cpu["key"] == "aws:4:cloudwatch:us-east-1:web-cpu-high" and cpu["state"] == "open"
    assert cpu["severity"] == "warning" and cpu["entity_type"] == "device" and cpu["entity_id"] == f"i:{INSTANCE}"
    assert cpu["entity_name"] == "web-01" and cpu["site"] == "vpc-0example" and cpu["tracker_scope"] == ""
    assert cpu["started_at"] == "2026-11-20 08:00:00" and "Threshold Crossed" in cpu["message"]
    assert cpu["event_sub_type"] == "AWS/EC2/CPUUtilization"
    assert cpu["detail"]["dimensions"] == [f"InstanceId={INSTANCE}"] and cpu["detail"]["region"] == R1
    # The word "critical" makes it critical; an untracked instance is account-level.
    assert disk["severity"] == "critical" and disk["entity_id"] == ""
    assert composite["event_sub_type"] == "Composite alarm" and composite["severity"] == "critical"
    assert composite["detail"]["rule"].startswith("ALARM(")


def test_a_managed_service_is_matched_by_its_resource_uid():
    index = _tracked(("service", "aws:rds_instance:orders-db", "orders-db"))
    found = aws.resource_entity(index, "arn:aws:rds:us-east-1:123456789012:db:orders-db")
    assert found and found["entity_id"] == "aws:rds_instance:orders-db"
    assert aws.resource_entity(index, "nothing-here") is None


def test_health_events_per_tracked_entity_and_per_event():
    index = _tracked(("device", f"i:{INSTANCE}", "web-01"))
    retire = aws_sample.health_event()
    outage = aws_sample.health_event("AWS_EC2_OPERATIONAL_ISSUE", category="issue", status="open", scope="PUBLIC")
    elsewhere = aws_sample.health_event(
        "AWS_EC2_OPERATIONAL_ISSUE", category="issue", status="open", region="eu-west-1"
    )
    entities = [
        aws_sample.health_entity(retire),
        aws_sample.health_entity(retire, aws_sample.ALERT_OTHER_INSTANCE),
        aws_sample.health_entity(retire, "i-0resolved000000000", status="RESOLVED"),
    ]
    found = aws.health_events(4, "Example AWS", [R1, R2], [retire, outage, elsewhere], entities, index)
    tracked, rest, public = found
    assert tracked["entity_id"] == f"i:{INSTANCE}" and tracked["severity"] == "warning"
    assert tracked["key"].startswith("aws:4:health:") and tracked["title"].startswith("AWS Health scheduled change")
    assert "Upcoming" in tracked["message"]
    assert rest["entity_id"] == "" and rest["detail"]["entities"] == [aws_sample.ALERT_OTHER_INSTANCE]
    assert rest["detail"]["entity_count"] == 2
    # A public issue of a region in scope: a warning; a region out of scope is left out.
    assert public["severity"] == "warning" and public["condition"] == "health_issue"
    assert aws.health_severity({"eventTypeCategory": "issue", "eventScopeCode": "ACCOUNT_SPECIFIC"}) == "critical"
    assert aws.health_severity({"eventTypeCategory": "accountNotification"}) == "info"


def test_ec2_status_checks_and_scheduled_events():
    index = _tracked(("device", f"i:{INSTANCE}", "web-01"))
    statuses = [
        aws_sample.instance_status(system="impaired", events=[aws_sample.scheduled_event()]),
        aws_sample.instance_status(
            aws_sample.ALERT_OTHER_INSTANCE,
            status="insufficient-data",
            ebs="impaired",
            events=[aws_sample.scheduled_event(done=True)],
        ),
    ]
    found, unknown = aws.instance_status_events(4, "Example AWS", R1, statuses, index, NOW)
    system, reboot, ebs = found
    assert system["key"] == f"aws:4:ec2_status:us-east-1:{INSTANCE}:system" and system["severity"] == "critical"
    assert system["tracker_scope"] == "entity" and system["entity_id"] == f"i:{INSTANCE}"
    assert system["started_at"] == "2026-11-20 08:00:00"
    assert reboot["condition"] == "ec2_scheduled_event" and reboot["severity"] == "warning"
    assert "not before 2026-11-25 02:00:00" in reboot["message"]
    assert ebs["severity"] == "warning" and ebs["entity_id"] == "" and ebs["tracker_scope"] == ""
    assert unknown == [f"aws:4:ec2_status:us-east-1:{aws_sample.ALERT_OTHER_INSTANCE}:instance"]


# ── Azure normalisation ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("severity", "expected"),
    [
        ("Sev0", "critical"),
        ("Sev1", "critical"),
        ("Sev2", "warning"),
        ("Sev3", "info"),
        ("Sev4", "info"),
        ("", "warning"),
    ],
)
def test_azure_severity_mapping(severity, expected):
    (event,) = azure.monitor_alert_events(
        9, "Example Azure", "sub", [azure_sample.monitor_alert(severity=severity)], {}
    )
    assert event["severity"] == expected


def test_azure_monitor_alerts_and_resource_health():
    sub = azure_sample.ALERT_SUBSCRIPTION
    index = _tracked(
        ("device", f"vm:{sub}:rg-app:app-vm-01", "app-vm-01"),
        ("device", f"vng:{sub}:rg-hub:hub-vpn-gw", "hub-vpn-gw"),
    )
    alerts = [
        azure_sample.monitor_alert(),
        azure_sample.monitor_alert("2", condition="Resolved"),
        azure_sample.monitor_alert("3", state="Closed"),
    ]
    (fired,) = azure.monitor_alert_events(9, "Example Azure", sub, alerts, index)
    assert fired["key"] == "azure:9:monitor_alerts:11111111-0000-0000-0000-000000000001"
    assert fired["entity_id"] == f"vm:{sub}:rg-app:app-vm-01" and fired["title"] == "app-vm-cpu"
    assert fired["started_at"] == "2026-11-20 08:00:00" and fired["event_sub_type"] == "Platform Sev1"
    statuses = [
        azure_sample.availability_status(),
        azure_sample.availability_status(azure_sample.ALERT_GATEWAY_ID, "Degraded"),
        azure_sample.availability_status(azure_sample.ALERT_VM_ID.replace("01", "02"), "Unknown"),
        azure_sample.availability_status(azure_sample.ALERT_VM_ID.replace("01", "03"), "Available"),
    ]
    found, unknown = azure.resource_health_events(9, "Example Azure", sub, statuses, index, NOW)
    down, degraded = found
    assert down["severity"] == "critical" and down["tracker_scope"] == "entity" and down["entity_name"] == "app-vm-01"
    assert down["condition"] == "resource_health_unavailable" and "host failure" in down["message"]
    assert degraded["severity"] == "warning" and degraded["entity_id"] == f"vng:{sub}:rg-hub:hub-vpn-gw"
    assert len(unknown) == 1 and unknown[0].startswith("azure:9:resource_health:")
    # A resource ID is matched whatever its case.
    assert azure.candidates(azure_sample.ALERT_VM_ID.upper())[0].lower() == f"azure:vm:{sub}:rg-app:app-vm-01"


# ── AWS provider ─────────────────────────────────────────────────────────────


class _FakeClient:
    def __init__(self, service: str, region: str, answers: dict, calls: list) -> None:
        self.service, self.region, self.answers, self.calls = service, region, answers, calls

    def __getattr__(self, operation: str):
        def call(**kwargs):
            self.calls.append((self.service, self.region, operation))
            answer = self.answers.get((self.service, self.region, operation), {})
            if isinstance(answer, list):
                answer = answer.pop(0) if answer else {}
            if isinstance(answer, Exception):
                raise answer
            return answer

        return call


class _FakeSession:
    def __init__(self, answers: dict, calls: list) -> None:
        self.answers, self.calls = answers, calls

    def client(self, service: str, region: str):
        return _FakeClient(service, region, self.answers, self.calls)


class _ClientError(Exception):
    """botocore's ClientError shape (``response["Error"]``)."""

    def __init__(self, code: str, message: str = "refused") -> None:
        super().__init__(message)
        self.response = {"Error": {"Code": code, "Message": message}}


def _aws(monkeypatch, answers: dict, regions=(R1, R2)) -> list:
    calls: list = []
    monkeypatch.setattr(aws_routes, "_require_sdk", lambda: None)
    monkeypatch.setattr(aws_routes, "_session", lambda auth: _FakeSession(answers, calls))
    monkeypatch.setattr(aws_routes, "_regions", lambda account, session: list(regions))
    monkeypatch.setattr(aws_routes, "_client", lambda session, service, region: session.client(service, region))
    return calls


async def _aws_account(name: str = "Example AWS") -> dict:
    account = await db_module.create_cloud_account(
        "aws",
        name,
        account_identifier=aws_sample.ALERT_ACCOUNT,
        region_scope=f"{R1},{R2}",
        auth_config_json={"access_key_id": "AKIDEXAMPLE", "secret_access_key": "example-secret"},
    )
    assert account
    return account


async def _feed_row(provider: str, account_id: int) -> dict:
    rows = await db_module.list_vendor_alert_feeds(provider, "current_state")
    (row,) = [r for r in rows if r["org_ref"] == account_id]
    return row


async def _open(provider: str) -> dict[str, dict]:
    return {r["alert_key"]: r for r in await db_module.list_vendor_alerts(provider=provider)}


async def test_a_complete_region_resolves_what_it_no_longer_reports(monkeypatch, notifications):
    account = await _aws_account()
    cw1, cw2 = ("cloudwatch", R1, "describe_alarms"), ("cloudwatch", R2, "describe_alarms")
    answers: dict = {
        cw1: [aws_sample.describe_alarms([aws_sample.metric_alarm()])],
        cw2: [aws_sample.describe_alarms([aws_sample.metric_alarm("api-errors", region=R2)])],
        ("ec2", R1, "describe_instance_status"): {"InstanceStatuses": []},
        ("ec2", R2, "describe_instance_status"): {"InstanceStatuses": []},
        ("health", R1, "describe_events"): {"events": []},
    }
    _aws(monkeypatch, answers)
    first = await feeds.run_poll_cycle("aws")
    assert first["polled"] == 1 and first["failed"] == 0 and first["new"] == 2 and first["alerted"] == 2
    stored = await _open("aws")
    assert set(stored) == {
        f"aws:{account['id']}:cloudwatch:{R1}:web-cpu-high",
        f"aws:{account['id']}:cloudwatch:{R2}:api-errors",
    }
    assert {r["org_ref"] for r in stored.values()} == {AWS_ORG_REF}
    assert {r["org_name"] for r in stored.values()} == {"Example AWS"}
    assert len(notifications) == 2 and "Example AWS" in notifications[0]["message"]
    # The shared list searches an AWS feed like the others and names its account.
    found = await feeds.list_vendor_alerts_api(
        provider="aws", include_resolved=False, org_ref=None, limit=500, q="API-ERR"
    )
    assert [a["alert_key"] for a in found["alerts"]] == [f"aws:{account['id']}:cloudwatch:{R2}:api-errors"]
    assert found["total"] == 1
    assert found["sources"] == [{"provider": "aws", "org_ref": AWS_ORG_REF, "org_name": "Example AWS", "count": 2}]
    row = await _feed_row("aws", account["id"])
    assert row["feed_status"] == "ok" and row["last_error"] == ""

    # Next poll: us-east-1 read in full without the alarm, us-west-2 failed.
    answers[cw1] = [aws_sample.describe_alarms([])]
    answers[cw2] = [_ClientError("Throttling", "Rate exceeded")]
    second = await feeds.run_poll_cycle("aws", force=True)
    assert second["failed"] == 0 and second["resolved"] == 1
    assert set(await _open("aws")) == {f"aws:{account['id']}:cloudwatch:{R2}:api-errors"}
    row = await _feed_row("aws", account["id"])
    # Partial: shown, not backed off.
    assert row["feed_status"] == "partial" and "CloudWatch alarms in us-west-2" in row["last_error"]
    assert row["failures"] == 0 and row["next_poll_at"] == ""
    resolved = [n for n in notifications if n.get("alert_type") == "vendor_alert"]
    assert len(resolved) == 2


async def test_a_failed_read_resolves_nothing_and_backs_off(monkeypatch, notifications):
    account = await _aws_account()
    answers: dict = {("cloudwatch", R1, "describe_alarms"): [aws_sample.describe_alarms([aws_sample.metric_alarm()])]}
    _aws(monkeypatch, answers, regions=(R1,))
    feeds._CONFIG["aws"] = feeds.sanitize_config({"disabled_parts": ["health", "ec2_status"]}, aws_routes.PROVIDER)
    await feeds.run_poll_cycle("aws")
    assert len(await _open("aws")) == 1
    answers[("cloudwatch", R1, "describe_alarms")] = [_ClientError("AccessDeniedException", "not authorized")]
    result = await feeds.run_poll_cycle("aws", force=True)
    assert result["failed"] == 1 and result["sources"][0]["feed_status"] == "no_access"
    assert len(await _open("aws")) == 1
    row = await _feed_row("aws", account["id"])
    assert row["failures"] == 1 and row["next_poll_at"] > row["last_poll_at"] and "not authorized" in row["last_error"]


async def test_a_page_bound_reads_in_part_and_resolves_nothing(monkeypatch):
    await _aws_account()
    pages = [aws_sample.describe_alarms([aws_sample.metric_alarm()], token="t1")]
    pages += [aws_sample.describe_alarms([], token=f"t{n}") for n in range(2, 20)]
    answers: dict = {("cloudwatch", R1, "describe_alarms"): pages}
    _aws(monkeypatch, answers, regions=(R1,))
    feeds._CONFIG["aws"] = feeds.sanitize_config({"disabled_parts": ["health", "ec2_status"]}, aws_routes.PROVIDER)
    await feeds.run_poll_cycle("aws")
    assert len(await _open("aws")) == 1
    # Ten pages and still a token: read in part, the stored alert is kept.
    answers[("cloudwatch", R1, "describe_alarms")] = [aws_sample.describe_alarms([], token="more")] * 12
    result = await feeds.run_poll_cycle("aws", force=True)
    assert result["resolved"] == 0 and len(await _open("aws")) == 1
    assert "read in part" in result["sources"][0]["note"]


async def test_health_without_a_support_plan_is_a_status_not_a_failure(monkeypatch):
    account = await _aws_account()
    answers: dict = {
        ("cloudwatch", R1, "describe_alarms"): aws_sample.describe_alarms([aws_sample.metric_alarm()]),
        ("health", R1, "describe_events"): _ClientError(aws.HEALTH_PLAN_CODE, "The AWS account is not subscribed"),
    }
    calls = _aws(monkeypatch, answers, regions=(R1,))
    feeds._CONFIG["aws"] = feeds.sanitize_config({"disabled_parts": ["ec2_status"]}, aws_routes.PROVIDER)
    result = await feeds.run_poll_cycle("aws")
    assert result["failed"] == 0 and result["new"] == 1
    row = await _feed_row("aws", account["id"])
    assert row["feed_status"] == "partial" and row["last_error"] == aws.HEALTH_PLAN_NOTE and row["failures"] == 0
    assert "health_refused_until" in row["feed_cursor"]
    # The next poll does not ask Health again; CloudWatch is still read.
    await feeds.run_poll_cycle("aws", force=True)
    assert [c for c in calls if c[0] == "health"] == [("health", R1, "describe_events")]
    assert [c for c in calls if c[0] == "cloudwatch"] == [("cloudwatch", R1, "describe_alarms")] * 2
    assert (await _feed_row("aws", account["id"]))["last_error"] == aws.HEALTH_PLAN_NOTE


async def test_health_events_name_their_affected_entities(monkeypatch):
    await _aws_account()
    event = aws_sample.health_event()
    answers: dict = {
        ("health", R1, "describe_events"): {"events": [event]},
        ("health", R1, "describe_affected_entities"): {"entities": [aws_sample.health_entity(event)]},
    }
    calls = _aws(monkeypatch, answers, regions=(R1,))
    feeds._CONFIG["aws"] = feeds.sanitize_config({"disabled_parts": ["cloudwatch", "ec2_status"]}, aws_routes.PROVIDER)
    assert (await feeds.run_poll_cycle("aws"))["new"] == 1
    (row,) = (await _open("aws")).values()
    assert row["event_type"] == "AWS Health" and row["detail"]["entities"] == [INSTANCE]
    assert ("health", R1, "describe_affected_entities") in calls


async def test_a_missing_sdk_is_a_feed_status(monkeypatch):
    account = await _aws_account()

    def _missing():
        raise aws_routes.CloudCollectorUnavailable("The AWS alert feed requires boto3")

    monkeypatch.setattr(aws_routes, "_require_sdk", _missing)
    result = await feeds.run_poll_cycle("aws")
    assert result["failed"] == 1
    row = await _feed_row("aws", account["id"])
    assert "boto3 is not installed" in row["last_error"] and row["feed_status"] == "error"
    # An access-type problem: backed off for up to an hour.
    assert row["next_poll_at"] > row["last_poll_at"]


async def test_aws_errors_are_described():
    describe = aws_routes.describe_error
    assert describe(_ClientError("UnauthorizedOperation")).access
    limited = describe(_ClientError("ThrottlingException"))
    assert limited.feed_status == "rate_limited" and not limited.access
    assert describe(_ClientError("InternalError")).feed_status == "error"


async def test_an_alarm_on_a_tracked_instance_is_muted_with_it(monkeypatch, notifications):
    await _aws_account()
    snapshot = {
        "nodes": [
            {"id": f"i:{INSTANCE}", "kind": "server", "label": "web-01", "site": "vpc-0example", "status": "online"}
        ],
        "edges": [],
        "sites": [{"id": "vpc-0example", "name": "Production VPC"}],
    }
    await tracking.record_snapshot_states("aws", AWS_ORG_REF, snapshot, now=NOW)
    await db_module.create_topology_mute(
        "aws",
        AWS_ORG_REF,
        "entity",
        entity_type="device",
        entity_id=f"i:{INSTANCE}",
        reason="rebuild",
        created_by="admin",
    )
    answers: dict = {("cloudwatch", R1, "describe_alarms"): aws_sample.describe_alarms([aws_sample.metric_alarm()])}
    _aws(monkeypatch, answers, regions=(R1,))
    feeds._CONFIG["aws"] = feeds.sanitize_config({"disabled_parts": ["health", "ec2_status"]}, aws_routes.PROVIDER)
    await feeds.run_poll_cycle("aws")
    (row,) = (await _open("aws")).values()
    assert row["entity_type"] == "device" and row["entity_id"] == f"i:{INSTANCE}" and row["site"] == "Production VPC"
    assert row["alert_via"] == "muted" and notifications == []


async def test_a_part_switched_off_resolves_its_alerts(monkeypatch):
    await _aws_account()
    answers: dict = {("cloudwatch", R1, "describe_alarms"): aws_sample.describe_alarms([aws_sample.metric_alarm()])}
    calls = _aws(monkeypatch, answers, regions=(R1,))
    feeds._CONFIG["aws"] = feeds.sanitize_config({"disabled_parts": ["health", "ec2_status"]}, aws_routes.PROVIDER)
    await feeds.run_poll_cycle("aws")
    assert len(await _open("aws")) == 1
    feeds._CONFIG["aws"] = feeds.sanitize_config(
        {"disabled_parts": ["health", "ec2_status", "cloudwatch"]}, aws_routes.PROVIDER
    )
    result = await feeds.run_poll_cycle("aws", force=True)
    assert result["resolved"] == 1 and await _open("aws") == {}
    assert len([c for c in calls if c[0] == "cloudwatch"]) == 1
    # Switched on again: the alarm never left ALARM (its start is older than
    # the resolve), and it is open again because it is read as open now.
    feeds._CONFIG["aws"] = feeds.sanitize_config({"disabled_parts": ["health", "ec2_status"]}, aws_routes.PROVIDER)
    again = await feeds.run_poll_cycle("aws", force=True)
    assert again["alerted"] == 1 and len(await _open("aws")) == 1


async def test_a_region_out_of_scope_and_an_account_no_longer_polled_resolve(monkeypatch):
    account = await _aws_account()
    answers: dict = {
        ("cloudwatch", R1, "describe_alarms"): aws_sample.describe_alarms([aws_sample.metric_alarm()]),
        ("cloudwatch", R2, "describe_alarms"): aws_sample.describe_alarms(
            [aws_sample.metric_alarm("api-errors", region=R2)]
        ),
    }
    feeds._CONFIG["aws"] = feeds.sanitize_config({"disabled_parts": ["health", "ec2_status"]}, aws_routes.PROVIDER)
    _aws(monkeypatch, answers)
    await feeds.run_poll_cycle("aws")
    assert len(await _open("aws")) == 2
    # us-west-2 leaves the account's region scope: nothing reads it any more.
    _aws(monkeypatch, answers, regions=(R1,))
    result = await feeds.run_poll_cycle("aws", force=True)
    assert result["resolved"] == 1
    assert set(await _open("aws")) == {f"aws:{account['id']}:cloudwatch:{R1}:web-cpu-high"}
    # The account is disabled: its alerts would stay open for ever.
    await db_module.update_cloud_account(account["id"], enabled=False)
    result = await feeds.run_poll_cycle("aws", force=True)
    assert result["polled"] == 0 and result["resolved"] == 1 and await _open("aws") == {}


def test_orphaned_keys_only_of_sources_no_longer_polled():
    stored = ["aws:7:cloudwatch:us-east-1:a", "aws:8:health:b", "aws:x:c", "cato:7:d", "odd"]
    assert feeds.orphaned_keys("aws", stored, {7}) == ["aws:8:health:b"]
    assert feeds.orphaned_keys("aws", stored, set()) == ["aws:7:cloudwatch:us-east-1:a", "aws:8:health:b"]


async def test_orphaned_and_expired_alerts_close_without_a_recovery_notice(monkeypatch):
    closed: list[tuple] = []

    async def _resolve(key, resolved_by="auto-resolved", **kw):
        closed.append((key, resolved_by, kw.get("notify", True)))
        return 1

    async def _keys(provider, prefix):
        return ["aws:8:health:b"]

    async def _done(provider, keys):
        return [{"alert_key": k, "alert_state": "open"} for k in keys]

    monkeypatch.setattr(feeds, "_CONFIG", {})
    monkeypatch.setattr(db_monitoring, "resolve_monitoring_alerts", _resolve)
    monkeypatch.setattr(feeds.db, "resolve_monitoring_alerts", _resolve)
    monkeypatch.setattr(feeds.db, "list_open_vendor_alert_keys", _keys)
    monkeypatch.setattr(feeds.db, "resolve_vendor_alerts", _done)
    monkeypatch.setattr(feeds.db, "expire_vendor_alerts", lambda provider, hours: _done(provider, ["aws:9:x"]))

    assert await feeds.resolve_orphaned("aws", {7}) == 1
    assert await feeds.expire("aws") == 1
    assert [(c[1], c[2]) for c in closed] == [(feeds.ORPHANED_BY, False), (feeds.EXPIRED_BY, False)]
    assert all(c[1] != "auto-resolved" for c in closed)


# ── Azure provider ───────────────────────────────────────────────────────────


async def _azure_account() -> dict:
    account = await db_module.create_cloud_account(
        "azure",
        "Example Azure",
        account_identifier=azure_sample.ALERT_SUBSCRIPTION,
        auth_config_json={"subscription_id": azure_sample.ALERT_SUBSCRIPTION},
    )
    assert account
    return account


def _azure(monkeypatch, answers: dict) -> list[str]:
    calls: list[str] = []

    async def send(method: str, url: str, **kwargs) -> httpx.Response:
        assert method == "GET" and kwargs["headers"]["Authorization"] == "Bearer token-example"
        calls.append(url)
        if "/backupJobs" in url:
            part = "backupjobs"
        elif "AlertsManagement/alerts/" in url:
            part = "alertdetail"
        else:
            part = "alertsmanagement" if "AlertsManagement" in url else "resourcehealth"
        answer = answers[part]
        answer = answer.pop(0) if isinstance(answer, list) else answer
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)

    monkeypatch.setattr(azure_routes, "_SEND", send)
    monkeypatch.setattr(azure_routes, "_token", lambda auth: "token-example")
    return calls


async def test_azure_poll_resolves_per_part_and_keeps_unknown(monkeypatch, notifications):
    account = await _azure_account()
    answers: dict = {
        "alertsmanagement": azure_sample.arm_page([azure_sample.monitor_alert()]),
        "resourcehealth": azure_sample.arm_page([azure_sample.availability_status()]),
    }
    calls = _azure(monkeypatch, answers)
    first = await feeds.run_poll_cycle("azure")
    assert first["failed"] == 0 and first["new"] == 2
    assert all(url.startswith("https://management.azure.com/subscriptions/") for url in calls)
    assert "api-version=2019-03-01" in calls[0] and "monitorCondition=Fired" in calls[0]
    assert "api-version=2025-05-01" in calls[1]
    stored = await _open("azure")
    assert {r["org_ref"] for r in stored.values()} == {AZURE_ORG_REF}

    # The alert resolved; the VM's health is Unknown (left open); a 403 on
    # nothing else.
    answers["alertsmanagement"] = azure_sample.arm_page([azure_sample.monitor_alert(condition="Resolved")])
    answers["resourcehealth"] = azure_sample.arm_page([azure_sample.availability_status(state="Unknown")])
    second = await feeds.run_poll_cycle("azure", force=True)
    assert second["resolved"] == 1
    (left,) = (await _open("azure")).values()
    assert left["condition"] == "resource_health_unavailable"
    answers["resourcehealth"] = azure_sample.arm_page([azure_sample.availability_status(state="Available")])
    assert (await feeds.run_poll_cycle("azure", force=True))["resolved"] == 1
    assert await _open("azure") == {}
    assert (await _feed_row("azure", account["id"]))["feed_status"] == "ok"


def _backup_detail(found: list[dict]) -> dict:
    (event,) = found
    return event["detail"]


def test_azure_backup_failure_detail_keeps_sources_apart():
    sub = azure_sample.ALERT_SUBSCRIPTION
    alert = azure_sample.backup_alert()
    plain = azure.monitor_alert_events(9, "Example Azure", sub, [alert], {})
    job = azure_sample.backup_job()
    context = {"JobId": azure_sample.BACKUP_JOB_ID, "ProtectedItemName": "app-vm-01"}
    rich = azure.monitor_alert_events(
        9, "Example Azure", sub, [alert], {}, {azure.alert_short_id(alert): {"context": context, "job": job}}
    )
    # Same identity and wording with or without the detail.
    for key in ("key", "condition", "title", "message", "severity", "started_at"):
        assert plain[0][key] == rich[0][key]
    sparse, detail = _backup_detail(plain), _backup_detail(rich)
    assert "backup_error_message" not in sparse and sparse["rule_description"].startswith("Fires when")
    assert sparse["backup_vault"] == "example-vault" and "detail_sources" not in sparse
    assert detail["backup_item"] == "app-vm-01" and detail["backup_operation"] == "Backup"
    assert detail["backup_job_id"] == azure_sample.BACKUP_JOB_ID and detail["backup_job_time"] == "2026-11-20 08:00:00"
    assert detail["backup_error_code"] == "400042" and "VM agent" in detail["backup_error_message"]
    assert detail["backup_recommendations"] == ["Restart the VM agent service.", "Retry the backup."]
    assert detail["rule_description"] == "Fires when a scheduled backup in the vault fails"
    sources = dict(s.split("=") for s in detail["detail_sources"])
    assert sources["rule_description"] == "alert_rule" and sources["backup_error_message"] == "backup_job"
    # A context alone is labelled as the context, not as a job.
    only = azure.monitor_alert_events(
        9, "Example Azure", sub, [alert], {}, {azure.alert_short_id(alert): {"context": {"errorString": "Quota"}}}
    )
    only_detail = _backup_detail(only)
    assert only_detail["backup_error_message"] == "Quota"
    assert dict(s.split("=") for s in only_detail["detail_sources"])["backup_error_message"] == "alert_context"


def test_azure_backup_job_matching_is_certain_or_nothing():
    vault = azure_sample.ALERT_VAULT_ID
    other = azure_sample.backup_job("22222222-0000-0000-0000-00000000000b", item="db-vm-02")
    mine = azure_sample.backup_job()
    started = "2026-11-20 08:30:00"
    assert azure.match_job([other, mine], vault, {"job_id": azure_sample.BACKUP_JOB_ID}, started) is mine
    assert azure.match_job([other], vault, {"job_id": azure_sample.BACKUP_JOB_ID}, started) is None
    # A job of another vault, or one that did not fail, is not the alert's.
    foreign = azure_sample.backup_job(vault=azure_sample.ALERT_VAULT_ID.replace("example-vault", "other-vault"))
    assert azure.match_job([foreign], vault, {"job_id": azure_sample.BACKUP_JOB_ID}, started) is None
    done = azure_sample.backup_job(status="Completed")
    assert azure.match_job([done], vault, {"job_id": azure_sample.BACKUP_JOB_ID}, started) is None
    # By item and time: the one failed job; two candidates, a far job or no item match nothing.
    assert azure.match_job([other, mine], vault, {"item": "App-VM-01"}, started) is mine
    twin = azure_sample.backup_job("22222222-0000-0000-0000-00000000000c")
    assert azure.match_job([mine, twin], vault, {"item": "app-vm-01"}, started) is None
    late = azure_sample.backup_job(start="2026-11-19T08:00:00Z")
    assert azure.match_job([late], vault, {"item": "app-vm-01"}, started) is None
    assert azure.match_job([mine], vault, {}, started) is None
    assert azure.match_job([mine], vault, {"item": "app-vm-01"}, "") is None


def test_ordinary_azure_alerts_and_foreign_vaults_are_not_backup_failures():
    sub = azure_sample.ALERT_SUBSCRIPTION
    assert not azure.is_backup_failure(azure_sample.monitor_alert())
    assert not azure.is_backup_failure(azure_sample.backup_alert() | {"properties": {"essentials": {}}})
    (event,) = azure.monitor_alert_events(9, "Example Azure", sub, [azure_sample.monitor_alert()], {})
    assert not any(k.startswith("backup_") for k in event["detail"])
    other_sub = azure_sample.ALERT_VAULT_ID.replace(sub, "99999999-0000-0000-0000-000000000000")
    assert azure.vault_id(azure_sample.backup_alert(), sub) == azure_sample.ALERT_VAULT_ID
    alert = azure_sample.backup_alert()
    alert["properties"]["essentials"]["targetResource"] = other_sub
    assert azure.vault_id(alert, sub) == ""


async def test_azure_backup_failure_poll_adds_matched_job_detail(monkeypatch, notifications):
    await _azure_account()
    unrelated = azure_sample.backup_job("22222222-0000-0000-0000-00000000000b", item="db-vm-02")
    answers: dict = {
        "alertsmanagement": azure_sample.arm_page(
            [azure_sample.backup_alert(), azure_sample.monitor_alert("ordinary")]
        ),
        "alertdetail": {
            "properties": {"context": {"JobId": azure_sample.BACKUP_JOB_ID, "ProtectedItemName": "app-vm-01"}}
        },
        "backupjobs": azure_sample.backup_job(),
        "resourcehealth": azure_sample.arm_page([]),
    }
    calls = _azure(monkeypatch, answers)
    assert (await feeds.run_poll_cycle("azure"))["new"] == 2
    assert any("/alerts/11111111-0000-0000-0000-0000000000b1?" in url for url in calls)
    assert any(f"/backupJobs/{azure_sample.BACKUP_JOB_ID}?" in url for url in calls)
    assert len(calls) == 4  # the ordinary alert cost no extra read
    stored = await _open("azure")
    (backup,) = (r for r in stored.values() if r["condition"] == "azure_monitor_alert" and "backup" in str(r))
    assert "400042" in str(backup)

    # Item-and-time matching lists the vault's failed jobs: the unrelated job is ignored.
    answers["alertdetail"] = {"properties": {"context": {"BackupItemName": "app-vm-01"}}}
    # Each job gets its own error code so the stored alert shows which job it came from.
    unrelated["properties"]["errorDetails"][0]["errorCode"] = 500500
    mine = azure_sample.backup_job()
    mine["properties"]["errorDetails"][0]["errorCode"] = 400099
    answers["backupjobs"] = azure_sample.arm_page([unrelated, mine])
    assert (await feeds.run_poll_cycle("azure", force=True))["failed"] == 0
    (backup,) = (r for r in (await _open("azure")).values() if "backup" in str(r))
    assert "400099" in str(backup) and "500500" not in str(backup)


async def test_azure_cut_off_vault_job_list_is_not_matched(monkeypatch):
    sub = azure_sample.ALERT_SUBSCRIPTION
    alert = azure_sample.backup_alert()
    context = {"BackupItemName": "app-vm-01"}
    page = azure_sample.arm_page([azure_sample.backup_job()])
    answers: dict = {"alertsmanagement": None, "alertdetail": {"properties": {"context": context}}, "backupjobs": page}
    _azure(monkeypatch, answers)
    whole = await azure_routes.backup_enrichment("token-example", sub, [alert])
    (entry,) = whole.values()
    assert entry["job"]

    # The list was cut off at the page limit: a second failed job may be hidden.
    answers["backupjobs"] = [dict(page, nextLink="https://" + azure.ARM_HOST + "/backupJobs?page=2")] * 20
    cut = await azure_routes.backup_enrichment("token-example", sub, [alert])
    (entry,) = cut.values()
    assert "job" not in entry and entry["context"]


async def test_azure_denied_or_broken_backup_lookups_change_nothing(monkeypatch, notifications):
    await _azure_account()
    base = {
        "alertsmanagement": azure_sample.arm_page(
            [azure_sample.backup_alert(), azure_sample.monitor_alert("ordinary")]
        ),
        "resourcehealth": azure_sample.arm_page([]),
    }
    answers = dict(base, alertdetail=azure_sample.arm_page([]), backupjobs=azure_sample.arm_page([]))
    _azure(monkeypatch, answers)
    assert (await feeds.run_poll_cycle("azure"))["new"] == 2
    before = {k: (r["title"], r["condition"]) for k, r in (await _open("azure")).items()}

    denied = httpx.Response(403, json={"error": {"code": "AuthorizationFailed", "message": "no"}})
    answers["alertdetail"] = denied
    answers["backupjobs"] = denied
    result = await feeds.run_poll_cycle("azure", force=True)
    assert result["failed"] == 0 and result["new"] == 0 and result["resolved"] == 0
    assert {k: (r["title"], r["condition"]) for k, r in (await _open("azure")).items()} == before

    answers["alertdetail"] = httpx.Response(500, text="not json")
    result = await feeds.run_poll_cycle("azure", force=True)
    assert result["failed"] == 0 and len(await _open("azure")) == 2
    # The alert resolves as before when Azure stops reporting it fired.
    answers["alertsmanagement"] = azure_sample.arm_page([azure_sample.monitor_alert("ordinary")])
    assert (await feeds.run_poll_cycle("azure", force=True))["resolved"] == 1


async def test_azure_backup_context_survives_a_failed_job_read(monkeypatch, notifications):
    await _azure_account()
    context = {
        "JobId": azure_sample.BACKUP_JOB_ID,
        "ProtectedItemName": "app-vm-01",
        "Operation": "Backup",
        "ErrorCode": "UserErrorExample",
        "ErrorMessage": "The context's own error",
    }
    answers: dict = {
        "alertsmanagement": azure_sample.arm_page([azure_sample.backup_alert()]),
        "alertdetail": {"properties": {"context": context}},
        "backupjobs": httpx.Response(404, json={"error": {"code": "NotFound", "message": "no job"}}),
        "resourcehealth": azure_sample.arm_page([]),
    }
    _azure(monkeypatch, answers)
    assert (await feeds.run_poll_cycle("azure"))["new"] == 1
    (stored,) = (await _open("azure")).values()
    before = (stored["title"], stored["condition"])
    assert "The context's own error" in str(stored) and "alert_context" in str(stored)
    assert "backup_job" not in str(stored).replace("backup_job_id", "")

    answers["backupjobs"] = httpx.Response(403, json={"error": {"code": "AuthorizationFailed", "message": "no"}})
    result = await feeds.run_poll_cycle("azure", force=True)
    assert result["failed"] == 0 and result["new"] == 0 and result["resolved"] == 0
    (again,) = (await _open("azure")).values()
    assert (again["title"], again["condition"]) == before and "The context's own error" in str(again)
    answers["alertsmanagement"] = azure_sample.arm_page([])
    assert (await feeds.run_poll_cycle("azure", force=True))["resolved"] == 1


def _backup_events(enrichment=None):
    alert = azure_sample.backup_alert()
    learned = {azure.alert_short_id(alert): enrichment} if enrichment else None
    return azure.monitor_alert_events(9, "Example Azure", azure_sample.ALERT_SUBSCRIPTION, [alert], {}, learned)


def test_azure_backup_evidence_labels_who_said_what():
    context = {"JobId": azure_sample.BACKUP_JOB_ID, "ProtectedItemName": "app-vm-01"}
    (event,) = _backup_events({"context": context, "job": azure_sample.backup_job()})
    ev = azure.backup_evidence(event["detail"], event["started_at"])
    fields = {f["label"]: f for f in ev["fields"]}
    assert fields["Vault"]["value"] == "example-vault" and fields["Backup item"]["value"] == "app-vm-01"
    assert fields["Job ID"]["value"] == azure_sample.BACKUP_JOB_ID and fields["Job ID"]["source"] == "Azure Backup job"
    assert fields["Job started"]["value"] == "2026-11-20 08:00:00" and "Alert fired" not in fields
    assert fields["Job started"]["is_time"] is True and fields["Backup item"]["is_time"] is False
    assert fields["Job ID"]["is_time"] is False and fields["Vault"]["is_time"] is False
    assert ev["error"]["code"] == "400042" and "VM agent" in ev["error"]["message"]
    assert ev["error"]["source"] == "Azure Backup job" and ev["has_reason"] and ev["jobs_hint"] == ""
    assert ev["recommendations"] == ["Restart the VM agent service.", "Retry the backup."]
    # The rule's description stays its own text, never the error.
    assert ev["rule_description"] == "Fires when a scheduled backup in the vault fails"
    assert ev["error"]["message"] != ev["rule_description"]
    notice = azure.backup_notice(event["detail"])
    assert "Azure reported: 400042" in notice and "Job ID: " + azure_sample.BACKUP_JOB_ID in notice
    assert "Fires when" not in notice


def test_azure_backup_evidence_of_a_sparse_alert_says_no_reason_was_given():
    (event,) = _backup_events()
    ev = azure.backup_evidence(event["detail"], event["started_at"])
    assert ev["error"] is None and not ev["has_reason"] and ev["recommendations"] == []
    assert [f["label"] for f in ev["fields"]] == ["Vault", "Alert fired"]
    assert [f["is_time"] for f in ev["fields"]] == [False, True]
    assert "Backup jobs" in ev["jobs_hint"] and "no specific reason" in ev["jobs_hint"].lower()
    assert ev["rule_description"].startswith("Fires when")
    notice = azure.backup_notice(event["detail"])
    assert "no specific reason" in notice and "Backup Jobs view" in notice and "Azure reported" not in notice


def test_azure_backup_evidence_keeps_the_context_when_the_job_is_missing():
    context = {"JobId": azure_sample.BACKUP_JOB_ID, "ProtectedItemName": "app-vm-01", "ErrorMessage": "Quota"}
    (event,) = _backup_events({"context": context, "job": None})
    ev = azure.backup_evidence(event["detail"], event["started_at"])
    assert ev["error"]["message"] == "Quota" and ev["error"]["source"] == "Azure alert"
    # No source is the bare word "Azure" (the page reads "from the <source>").
    sources = {f["label"]: f["source"] for f in ev["fields"]}
    assert sources["Vault"] == "Azure alert rule" and sources["Job ID"] == "Azure alert"
    assert "Azure" not in {f["source"] for f in ev["fields"]}
    assert {f["label"]: f["value"] for f in ev["fields"]}["Job ID"] == azure_sample.BACKUP_JOB_ID


def test_azure_backup_evidence_is_none_for_other_alerts():
    (event,) = azure.monitor_alert_events(
        9, "Example Azure", azure_sample.ALERT_SUBSCRIPTION, [azure_sample.monitor_alert()], {}
    )
    assert azure.backup_evidence(event["detail"]) is None and azure.backup_notice(event["detail"]) == ""
    assert azure.backup_evidence(None) is None


def test_vendor_alert_message_carries_the_backup_notice_before_the_rule_text():
    from netcontrol.routes import vendor_alerts

    (event,) = _backup_events()
    row = dict(event, provider="azure")
    text = vendor_alerts.message_of(row)
    assert text.index("no specific reason") < text.index("Fires when")
    assert "Rule description: Fires when" in text
    other = vendor_alerts.message_of(dict(row, provider="aws"))
    assert "no specific reason" not in other


async def test_azure_backup_alert_page_evidence_reads_the_stored_row(monkeypatch, notifications):
    from netcontrol.routes import azure_backup_evidence

    await _azure_account()
    answers: dict = {
        "alertsmanagement": azure_sample.arm_page(
            [azure_sample.backup_alert(), azure_sample.monitor_alert("ordinary")]
        ),
        "alertdetail": {"properties": {"context": {}}},
        "backupjobs": azure_sample.arm_page([]),
        "resourcehealth": azure_sample.arm_page([]),
    }
    _azure(monkeypatch, answers)
    await feeds.run_poll_cycle("azure")
    stored = await _open("azure")
    backup_key = next(k for k, r in stored.items() if r["detail"].get("backup_vault"))
    other_key = next(k for k in stored if k != backup_key)

    def page_alert(key):
        return {"alert_type": "vendor_alert", "dedup_key": f"vendor_alert:{key}"}

    sparse = await azure_backup_evidence.alert_evidence(page_alert(backup_key))
    assert sparse["error"] is None and "Backup jobs" in sparse["jobs_hint"]
    assert await azure_backup_evidence.alert_evidence(page_alert(other_key)) is None
    assert await azure_backup_evidence.alert_evidence({"alert_type": "threshold", "dedup_key": "7:cpu"}) is None
    assert await azure_backup_evidence.alert_evidence(page_alert("azure:99:monitor_alerts:gone")) is None
    # A caller who cannot read the alert's host gets nothing.
    assert await azure_backup_evidence.alert_evidence(page_alert(backup_key), frozenset({1})) is None


async def test_azure_one_part_refused_and_a_foreign_next_link(monkeypatch):
    account = await _azure_account()
    answers: dict = {
        "alertsmanagement": azure_sample.arm_page([azure_sample.monitor_alert()]),
        "resourcehealth": azure_sample.arm_page([azure_sample.availability_status()]),
    }
    calls = _azure(monkeypatch, answers)
    await feeds.run_poll_cycle("azure")
    answers["alertsmanagement"] = httpx.Response(
        403, json={"error": {"code": "AuthorizationFailed", "message": "no read access"}}
    )
    answers["resourcehealth"] = azure_sample.arm_page([], next_link="https://elsewhere.example.com/next")
    result = await feeds.run_poll_cycle("azure", force=True)
    # Neither part was read in full: nothing resolved, nothing sent elsewhere.
    assert result["failed"] == 0 and result["resolved"] == 0 and len(await _open("azure")) == 2
    assert not [url for url in calls if httpx.URL(url).host == "elsewhere.example.com"]
    row = await _feed_row("azure", account["id"])
    assert row["feed_status"] == "partial" and "AuthorizationFailed" in row["last_error"]
    assert "Resource Health: read in part" in row["last_error"]


async def test_azure_errors_and_missing_identity(monkeypatch):
    account = await _azure_account()

    def _missing(auth):
        raise azure_routes.CloudCollectorUnavailable("no azure-identity")

    monkeypatch.setattr(azure_routes, "_token", _missing)
    await feeds.run_poll_cycle("azure")
    row = await _feed_row("azure", account["id"])
    assert "azure-identity is not installed" in row["last_error"]
    describe = azure_routes.describe_error
    assert describe(azure_routes.ArmError(429)).feed_status == "rate_limited"
    assert describe(azure_routes.ArmError(None)).feed_status == "unreachable"
    assert describe(azure_routes.ArmError(401, "InvalidAuthenticationToken")).access


# ── Settings and API ─────────────────────────────────────────────────────────


def test_cloud_feed_settings_parts_and_defaults(api):  # noqa: F811
    resp = api.get("/api/monitoring/vendor-alerts/aws/settings")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["config"]["interval_seconds"] == 300 and body["config"]["disabled_parts"] == []
    assert body["current_state"] is True
    assert [p["key"] for p in body["parts"]] == ["cloudwatch", "health", "ec2_status"]
    changed = api.put(
        "/api/monitoring/vendor-alerts/aws/settings", json={"disabled_parts": ["health", "bogus", "health"]}
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["config"]["disabled_parts"] == ["health"]
    assert [p["enabled"] for p in changed.json()["parts"]] == [True, False, True]
    azure_body = api.get("/api/monitoring/vendor-alerts/azure/settings").json()
    assert [p["key"] for p in azure_body["parts"]] == ["monitor_alerts", "resource_health"]
    # The Cato feed keeps its settings shape (no parts).
    cato = api.get("/api/monitoring/vendor-alerts/cato/settings").json()
    assert "disabled_parts" not in cato["config"] and cato["parts"] == [] and cato["current_state"] is False
    api._c.cookies.clear()
    assert api.get("/api/monitoring/vendor-alerts/aws/settings").status_code == 401
    assert api.post("/api/monitoring/vendor-alerts/azure/poll").status_code == 401


async def test_sample_accounts_are_not_polled():
    await db_module.create_cloud_account("aws", "Sample AWS", auth_type="sample")
    real = await _aws_account("Example AWS 2")
    sources = await aws_routes.PROVIDER.list_sources()
    assert [s["id"] for s in sources] == [real["id"]] and "auth_config_json" not in sources[0]


def test_azure_backup_jobs_path_does_not_hide_jobs_the_matcher_accepts():
    path = azure.backup_jobs_path("/subscriptions/s/resourceGroups/rg/providers/Microsoft.RecoveryServices/vaults/v")
    assert "$filter" not in path and path.endswith("api-version=" + azure.BACKUP_API_VERSION)
