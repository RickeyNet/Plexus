"""Durable source events, cross-server limits and the scoped fix review inbox."""

from __future__ import annotations

import json
from collections.abc import Iterable

from netcontrol.maintenance_schedule import suppression_matches

import routes.database as _dbcore
from routes.database import _LOGGER, row_to_dict, rows_to_list
from routes.db.jobs import target_scope_condition
from routes.db.saved_jobs import saved_job_access_condition
from routes.db.scalars import fetch_scalar

__all__ = [
    "delete_expired_fixes", "fix_event_batch", "settle_fix_event", "list_fix_proposals",
    "withdraw_old_fixes",
]


async def record_fix_event(
    db, *, alert_id: int | None = None, raised_severity: str | None = None, run_id: int | None = None
) -> bool:
    """Called inside a raise/reopen or finish transaction. No history scan,
    credential lookup or job preparation on the source's critical path."""
    try:
        async with db.atomic():
            return await _capture(db, alert_id, raised_severity, run_id)
    except Exception as exc:
        # Bad evidence must not roll back the alert or diagnosis.
        _LOGGER.warning("Cannot record fix source alert=%s run=%s: %s", alert_id, run_id, type(exc).__name__)
        return False


async def _capture(db, alert_id: int | None, raised_severity: str | None, run_id: int | None) -> bool:
    generation = await fetch_scalar(await db.execute("SELECT generation FROM fix_limits WHERE id = 2 AND enabled = 1"))
    if generation is None:
        return False
    kind = "diagnosis" if run_id else "alert"
    cursor = await db.execute(
        """SELECT id, revision, inventory_group_id, definition_json::jsonb->'trigger'->>'metric' AS metric,
                  definition_json::jsonb->'trigger'->>'finding_code' AS finding
           FROM fix_rules WHERE enabled = 1 AND updated_at <= NOW() AND definition_json::jsonb->'trigger'->>'kind' = ?""",
        (kind,),
    )
    rules = rows_to_list(await cursor.fetchall())
    if not rules:
        return False
    # interface_rules reads metric constants from the completed database facade.
    from netcontrol import interface_rules

    source = {}
    if run_id:
        cursor = await db.execute(
            """SELECT host_id, alert_id, alert_generation, runbook_id, runbook_version, finding_code
               FROM diagnosis_runs r WHERE id = ? AND status = 'finished'
               AND EXISTS (SELECT 1 FROM diagnosis_run_steps WHERE run_id = r.id AND result IN ('pass', 'fail'))
               AND NOT EXISTS (SELECT 1 FROM diagnosis_run_steps WHERE run_id = r.id AND result NOT IN
                               ('pass', 'fail', 'skipped'))""",
            (run_id,),
        )
        source = row_to_dict(await cursor.fetchone()) or {}
        if not source.get("host_id"):
            return False
        alert_id = source["alert_id"]
    if alert_id:
        cursor = await db.execute(
            """SELECT host_id, fix_generation, metric, alert_type, rule_id, dedup_key, poll_id, fix_condition_json
               FROM monitoring_alerts WHERE id = ? AND state = 'open' AND acknowledged = 0
               AND cleared_at IS NULL AND resolved_at IS NULL AND host_id IS NOT NULL""",
            (alert_id,),
        )
        alert = row_to_dict(await cursor.fetchone())
        if not alert or (
            run_id and (source["host_id"] != alert["host_id"] or source["alert_generation"] != alert["fix_generation"])
        ):
            return False
        parsed = interface_rules.parse_rule_alert_key(alert["dedup_key"])
        if alert["alert_type"] in ("recovery", "summary") or (parsed and parsed.summary):
            return False
        # A diagnosis can finish after a rule edit. Only the raising poll
        # knows the condition for this occurrence, even if it predates snapshots.
        condition_json = alert.pop("fix_condition_json")
        source.update(alert)
        if condition_json:
            source["condition"] = json.loads(condition_json)
        if not run_id:
            # A cooldown reopen retains the row's escalation history. Match
            # only the severity of the reading that began this occurrence.
            source["severity"] = raised_severity
    host_id = source["host_id"]
    cursor = await db.execute("SELECT group_id, device_type, ip_address, serial_number FROM hosts WHERE id = ?", (host_id,))
    host = row_to_dict(await cursor.fetchone())
    if not host:
        return False
    revisions = {
        r["id"]: r["revision"]
        for r in rules
        if r["inventory_group_id"] == host["group_id"]
        and (r["finding"] == source["finding_code"] if run_id else r["metric"] == source["metric"])
    }
    if not revisions:
        return False
    source.update(host, revisions=revisions, switch_generation=generation)
    metric = source.get("metric") or source.get("finding_code", "")
    if await _dbcore.is_alert_suppressed(host_id, metric, host["group_id"]):
        return False
    key = source.pop("dedup_key", "")
    port = interface_rules.interface_of_alert(key)
    if port:
        parsed = interface_rules.parse_rule_alert_key(key)
        if port[0] != host_id or key.split(":", 2)[1] != metric or (parsed and parsed.rule_id != source["rule_id"]):
            return False
        source["if_name"] = port[1]
        if source.get("poll_id"):
            # A current binding may not substitute for the raising poll's
            # identity, which stays in the occurrence's condition on repeats.
            source["interface_index"] = await _port_index(db, source, max_age=None)
            if "condition" in source and source["condition"].get("if_index") != source["interface_index"]:
                source["interface_index"] = None
    generation = source.get("fix_generation")
    source_key = f"run:{run_id}" if run_id else f"alert:{alert_id}:{generation}"
    # This short lock is separate from the proposal budget; a slow reviewer
    # or matcher never holds up an alert. Count overflow, never defer a flood.
    await db.execute("SELECT id FROM fix_limits WHERE id = 1 FOR UPDATE")
    if await fetch_scalar(await db.execute("SELECT COUNT(*) FROM fix_events WHERE outcome = ''")) >= 1000:
        await db.execute("UPDATE fix_limits SET overflow = overflow + 1 WHERE id = 1")
        return False
    cursor = await db.execute(
        """INSERT INTO fix_events (source_key, host_id, alert_id, generation, run_id, evidence_json)
           VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING RETURNING id""",
        (source_key, host_id, alert_id, generation, run_id, json.dumps(source)),
    )
    return bool(await cursor.fetchone())


async def _port_index(db, source: dict, max_age: int | None) -> int | None:
    """Pin an exact pair from the triggering poll. Even an alias must be unique."""
    from netcontrol.interface_rules import normalize_interface_name

    cursor = await db.execute(
        """SELECT i.if_name, i.if_index, i.polled_at::timestamptz >= p.polled_at::timestamptz AS current_poll,
                  EXTRACT(EPOCH FROM NOW() - i.polled_at::timestamptz) AS age
           FROM interface_stats i JOIN monitoring_polls p ON p.host_id = i.host_id
           WHERE p.id = ? AND i.host_id = ?""",
        (source["poll_id"], source["host_id"]),
    )
    name = source["if_name"]
    normalized = normalize_interface_name(name)
    rows = [r for r in await cursor.fetchall() if normalize_interface_name(r["if_name"]) == normalized]
    if len(rows) != 1 or rows[0]["if_name"] != name or not rows[0]["current_poll"]:
        return None
    if max_age is not None and not 0 <= rows[0]["age"] <= max_age:
        return None
    return rows[0]["if_index"]


async def fix_event_batch() -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT e.*, e.observed_at <= NOW() - INTERVAL '15 minutes' AS expired,
                      h.poll_interval_seconds, g.poll_interval_seconds AS group_seconds
               FROM fix_events e LEFT JOIN hosts h ON h.id = e.host_id
               LEFT JOIN inventory_groups g ON g.id = h.group_id
               WHERE e.outcome = '' ORDER BY e.id LIMIT 100"""
        )
        events = rows_to_list(await cursor.fetchall())
        if not events:
            return []
        cursor = await db.execute("SELECT * FROM fix_rules WHERE enabled = 1")
        rules = rows_to_list(await cursor.fetchall())
        for rule in rules:
            rule["definition"] = json.loads(rule.pop("definition_json"))
        for event in events:
            evidence = json.loads(event.pop("evidence_json"))
            event["evidence"] = evidence
            event["rules"] = [r for r in rules if evidence["revisions"].get(str(r["id"])) == r["revision"]]
        return events
    finally:
        await db.close()


async def lock_diagnosis_target(db, host_id: int, runbook_id: int) -> None:
    """Reserve even an absent running row until the insert or fix claim commits."""
    await db.execute(
        "SELECT pg_advisory_xact_lock(?, hashtext(?))",
        (0x44495447, f"{host_id}:{runbook_id}"),  # DITG
    )


async def lock_fix_source(db, event: dict, rule: dict, port_age: int | None) -> str:
    """Lock the source before inserting. A concurrent clear either wins here
    or withdraws the new proposal in the very transaction that ends the alert."""
    source = event["evidence"]
    host_id = event["host_id"]
    if event["alert_id"]:
        cursor = await db.execute(
            """SELECT id, dedup_key FROM monitoring_alerts WHERE id = ? AND host_id = ? AND fix_generation = ?
               AND state = 'open' AND acknowledged = 0 AND cleared_at IS NULL AND resolved_at IS NULL
               AND metric = ? AND alert_type = ? AND rule_id IS NOT DISTINCT FROM ? FOR SHARE""",
            (event["alert_id"], host_id, event["generation"], source["metric"], source["alert_type"], source["rule_id"]),
        )
        alert = await cursor.fetchone()
        if not alert:
            return "ended"
        if port_age is not None:
            from netcontrol.interface_rules import interface_of_alert

            if interface_of_alert(alert["dedup_key"]) != (host_id, source["if_name"]):
                return "port_changed"
    if event["run_id"]:
        if not event["alert_id"]:
            await lock_diagnosis_target(db, host_id, source["runbook_id"])
        cursor = await db.execute(
            """SELECT r.id FROM diagnosis_runs r JOIN diagnosis_runbooks b ON b.id = r.runbook_id
               WHERE r.id = ? AND r.host_id = ? AND r.status = 'finished' AND b.version = r.runbook_version
               AND r.alert_id IS NOT DISTINCT FROM ? AND r.alert_generation IS NOT DISTINCT FROM ?
               AND r.runbook_id = ? AND r.runbook_version = ? AND r.finding_code = ?
               AND (r.alert_id IS NOT NULL OR NOT EXISTS (SELECT 1 FROM diagnosis_runs n
                    WHERE n.host_id = r.host_id AND n.runbook_id = r.runbook_id
                    AND (n.status = 'running' OR (n.status = 'finished' AND n.id > r.id))))
               FOR SHARE OF r, b""",
            (event["run_id"], host_id, event["alert_id"], event["generation"],
             source["runbook_id"], source["runbook_version"], source["finding_code"]),
        )
        if not await cursor.fetchone():
            return "superseded"
    cursor = await db.execute(
        """SELECT f.id FROM fix_rules f JOIN hosts h ON h.group_id = f.inventory_group_id
           JOIN saved_jobs s ON s.id = f.saved_job_id AND s.version = f.saved_job_version AND s.playbook_id = f.playbook_id
           JOIN saved_job_credentials c ON c.user_id = f.owner_id AND c.saved_job_id = s.id AND c.credential_id = f.credential_id
           JOIN credentials cr ON cr.id = c.credential_id AND cr.owner_id = f.owner_id AND cr.is_service = 0
           JOIN playbooks pb ON pb.id = f.playbook_id
           WHERE f.id = ? AND f.revision = ? AND f.enabled = 1 AND h.id = ? AND h.device_type = ? AND h.ip_address = ?
           AND h.serial_number = ? AND h.group_id = ?
           FOR SHARE OF f, h, s, c, cr, pb""",
        (rule["id"], rule["revision"], host_id, source["device_type"], source["ip_address"],
         source.get("serial_number"), source["group_id"]),
    )
    if not await cursor.fetchone():
        return "changed"
    if port_age is not None and await _port_index(db, source, port_age) != source["interface_index"]:
        return "port_changed"
    metric = source.get("metric") or source.get("finding_code", "")
    if await _dbcore.is_alert_suppressed(host_id, metric, source["group_id"]):
        return "suppressed"
    return ""


async def _reserve(db, event: dict, rule: dict, plan: dict, port_age: int | None) -> tuple[str, int | None]:
    reason = await lock_fix_source(db, event, rule, port_age)
    if reason:
        return reason, None
    control = await db.execute("SELECT generation FROM fix_limits WHERE id = 2 AND enabled = 1 FOR UPDATE")
    if not plan.get("switch_generation") or await fetch_scalar(control) != plan["switch_generation"]:
        return "stopped", None
    host_id = event["host_id"]
    snapshot = json.dumps(plan, sort_keys=True)
    cursor = await db.execute(
        """SELECT p.id, p.state, p.plan_json FROM fix_proposals p JOIN monitoring_alerts a ON a.id = p.alert_id
           WHERE p.alert_id = ? AND (p.generation = ? OR
                 (p.state = 'still_failing' AND p.generation >= a.fix_occurrence_start))
             AND p.host_id = ? ORDER BY p.id LIMIT 1""",
        (event["alert_id"], event["generation"], host_id),
    )
    existing = await cursor.fetchone()
    if existing:
        if existing["state"] == "pending" and existing["plan_json"] == snapshot:
            return "supporting", existing["id"]
        return "competing", None
    for condition, limit, host_limit in (
        ("state IN ('pending', 'approved', 'running', 'verifying')", 100, 1),
        ("created_at > clock_timestamp() - INTERVAL '1 hour'", 60, 3),
    ):
        cursor = await db.execute(
            "SELECT COUNT(*), COUNT(*) FILTER (WHERE host_id = ?) FROM fix_proposals WHERE " + condition,  # nosec B608 - fixed predicates
            (host_id,),
        )
        total, local = await cursor.fetchone()
        if total >= limit or local >= host_limit:
            return "limit", None
    cursor = await db.execute(
        """INSERT INTO fix_proposals (event_id, host_id, alert_id, generation, rule_id, revision, plan_json, expires_at)
           SELECT id, host_id, alert_id, generation, ?, ?, ?, observed_at + INTERVAL '15 minutes'
           FROM fix_events WHERE id = ? AND observed_at > clock_timestamp() - INTERVAL '15 minutes' RETURNING id""",
        (rule["id"], rule["revision"], snapshot, event["id"]),
    )
    proposal_id = await fetch_scalar(cursor)
    return ("proposed" if proposal_id else "expired"), proposal_id


async def settle_fix_event(event: dict, outcome: str, *, rule=None, plan=None, port_age=None) -> str:
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            cursor = await db.execute("SELECT id FROM fix_events WHERE id = ? AND outcome = '' FOR UPDATE", (event["id"],))
            if not await cursor.fetchone():
                outcome = "already_processed"
            else:
                proposal_id = None
                if rule is not None and plan is not None:
                    outcome, proposal_id = await _reserve(db, event, rule, plan, port_age)
                await db.execute(
                    "UPDATE fix_events SET outcome = ?, proposal_id = ? WHERE id = ?",
                    (outcome, proposal_id, event["id"]),
                )
        await db.commit()
        return outcome
    finally:
        await db.close()


# The pending rows themselves are the durable in-app outbox. Evaluate access
# at delivery, including every linked source, rather than mailing a channel
# whose membership need not match the rule's reviewers.
_LIVE = """
    FROM fix_proposals p
    JOIN fix_events e ON e.id = p.event_id
    JOIN fix_limits lmt ON lmt.id = 2 AND lmt.enabled = 1 AND lmt.generation = (p.plan_json::jsonb->>'switch_generation')::bigint
    JOIN fix_rules f ON f.id = p.rule_id AND f.revision = p.revision AND f.enabled = 1
    JOIN users u ON u.id = f.owner_id AND u.disabled = 0
    JOIN hosts h ON h.id = p.host_id AND h.group_id = f.inventory_group_id
    JOIN saved_jobs s ON s.id = f.saved_job_id AND s.version = f.saved_job_version AND s.playbook_id = f.playbook_id
    JOIN saved_job_credentials c ON c.user_id = f.owner_id AND c.saved_job_id = s.id AND c.credential_id = f.credential_id
    LEFT JOIN monitoring_alerts a ON a.id = p.alert_id AND a.host_id = h.id AND a.fix_generation = p.generation
    LEFT JOIN alert_rules ar ON ar.id = COALESCE((f.definition_json::jsonb->'trigger'->>'alert_rule_id')::int,
                                                (e.evidence_json::jsonb->>'rule_id')::int)
    LEFT JOIN diagnosis_runs r ON r.id = e.run_id AND r.host_id = h.id AND r.status = 'finished'
    LEFT JOIN diagnosis_runbooks b ON b.id = r.runbook_id AND b.version = r.runbook_version
    WHERE p.state IN ('pending', 'approved') AND p.expires_at > NOW()
    AND h.device_type = e.evidence_json::jsonb->>'device_type' AND h.ip_address = e.evidence_json::jsonb->>'ip_address'
    AND (f.definition_json::jsonb->'trigger'->>'alert_rule_id' IS NULL OR (ar.enabled = 1 AND ar.id = a.rule_id))
    AND (p.alert_id IS NULL OR (a.state = 'open' AND a.acknowledged = 0 AND a.cleared_at IS NULL AND a.resolved_at IS NULL))
    AND (e.run_id IS NULL OR (b.id IS NOT NULL AND (r.alert_id IS NOT NULL OR NOT EXISTS (
        SELECT 1 FROM diagnosis_runs n WHERE n.host_id = h.id AND n.runbook_id = b.id
        AND n.status = 'finished' AND n.id > r.id))))
"""


async def withdraw_old_fixes() -> None:
    """Reconcile unstarted work after expiry, deletion, suppression or edits."""
    db = await _dbcore.get_db()
    try:
        # Serialize observation through cancellation with approvals and claims.
        # A silence observed here must stick even if lifted before a slot opens.
        async with db.atomic():
            await db.execute("SELECT id FROM fix_limits WHERE id = 2 FOR UPDATE")
        cursor = await db.execute(
            """SELECT p.id, h.group_id, h.id AS host_id, COALESCE(a.metric, r.finding_code) AS metric"""
            + _LIVE  # nosec B608 - constant joins
        )
        rows = rows_to_list(await cursor.fetchall())
        suppressed = []
        if rows:
            silences = await _dbcore.get_active_alert_suppressions()
            suppressed = [
                r["id"] for r in rows if suppression_matches(silences, r["host_id"], r["metric"], r["group_id"])
            ]
        await db.execute(
            """UPDATE fix_proposals SET ended_at = NOW(), actor = 'system',
                      reason = CASE WHEN expires_at <= NOW() THEN 'deadline' ELSE 'source_changed' END,
                      state = CASE WHEN expires_at <= NOW() THEN 'expired' ELSE 'stale' END
               WHERE state IN ('pending', 'approved') AND (id = ANY(?::bigint[]) OR id NOT IN (SELECT p.id """
            + _LIVE + "))",  # nosec B608 - constant joins
            (suppressed,),
        )
        await db.commit()
    finally:
        await db.close()


async def delete_expired_fixes(retention_days: int) -> None:
    """Keep occurrence keys while another finding could still refer to them."""
    age = (max(1, retention_days),)
    await _dbcore.chunked_delete(
        "fix_proposals",
        """ended_at < NOW() - make_interval(days => ?::int)
           AND NOT EXISTS (SELECT 1 FROM monitoring_alerts a WHERE a.id = fix_proposals.alert_id
                           AND ((a.fix_generation = fix_proposals.generation AND a.state = 'open')
                                OR (fix_proposals.state = 'still_failing' AND a.cleared_at IS NULL
                                    AND fix_proposals.generation >= a.fix_occurrence_start)))""",
        age,
    )
    await _dbcore.chunked_delete(
        "fix_transitions",
        "recorded_at < NOW() - make_interval(days => ?::int) AND NOT EXISTS "
        "(SELECT 1 FROM fix_proposals p WHERE p.id = fix_transitions.proposal_id)",
        age,
    )
    await _dbcore.chunked_delete(
        "fix_events",
        """outcome <> '' AND observed_at < NOW() - make_interval(days => ?::int)
           AND NOT EXISTS (SELECT 1 FROM fix_proposals p WHERE p.id = fix_events.proposal_id)""",
        age,
    )


# History keeps the original references after a rule edit or shutdown. As for
# fix_context/_access, require the current host, saved job and all linked sources.
_HISTORY = """
    SELECT p.id, p.revision, p.rule_id, p.host_id, h.hostname, p.alert_id, e.run_id,
           s.id AS saved_job_id, (p.plan_json::jsonb->>'saved_job_version')::int AS job_version,
           p.job_id, p.state, p.decided_by, p.decided_at, p.ended_at, p.rule_disabled, p.check_poll_id
    FROM fix_proposals p
    JOIN fix_events e ON e.id = p.event_id AND e.proposal_id = p.id AND e.host_id = p.host_id
        AND e.alert_id IS NOT DISTINCT FROM p.alert_id AND e.generation IS NOT DISTINCT FROM p.generation
    JOIN hosts h ON h.id = p.host_id
    JOIN saved_jobs s ON s.id = (p.plan_json::jsonb->>'saved_job_id')::int
    LEFT JOIN monitoring_alerts a ON a.id = p.alert_id AND a.host_id = h.id
    LEFT JOIN alert_rules ar ON ar.id = (e.evidence_json::jsonb->>'rule_id')::int
    WHERE p.state <> 'pending' AND (p.alert_id IS NULL OR a.id IS NOT NULL)
"""


async def list_fix_proposals(
    *,
    viewer_id: int | None,
    access_group_ids: Iterable[int],
    group_ids: Iterable[int] | None,
    host_groups: Iterable[int] | None,
    rule_scope: tuple[str, tuple],
    monitoring: bool,
    alert_id: int | None = None,
    run_id: int | None = None,
    history_offset: int | None = None,
) -> list[dict]:
    access, args = saved_job_access_condition(viewer_id, access_group_ids)
    params = list(args)
    # A wildcard alert trigger still needs access to the rule that actually
    # raised the alert. A supporting diagnosis must belong to that same host/source.
    where = [
        "e.evidence_json::jsonb->>'rule_id' IS NULL OR ar.id IS NOT NULL",
        """NOT EXISTS (
            SELECT 1 FROM fix_events l LEFT JOIN diagnosis_runs d ON d.id = l.run_id
            WHERE l.proposal_id = p.id AND l.run_id IS NOT NULL
              AND (d.host_id IS DISTINCT FROM p.host_id OR d.alert_id IS DISTINCT FROM p.alert_id))""",
    ]
    if access:
        where.append(access)
    if not monitoring:
        where.append("p.alert_id IS NULL")
    condition, values = rule_scope
    if condition:
        where.append(f"ar.id IS NULL OR ({condition})")
        params.extend(values)
    if host_groups is not None:
        where.append("h.group_id = ANY(?::int[])")
        params.append(list(host_groups))
    if group_ids is not None:
        ids = tuple(group_ids)
        if not ids:
            return []
        targets, values = target_scope_condition(ids, "1 = 1", (), "s")
        where.append(f"({targets})")
        params.extend(values)
    if alert_id is not None:
        where.append("p.alert_id = ?")
        params.append(alert_id)
    if run_id is not None:
        where.append("""EXISTS (SELECT 1 FROM fix_events l JOIN diagnosis_runs d ON d.id = l.run_id
                         WHERE l.proposal_id = p.id AND d.host_id = p.host_id AND d.id = ?)""")
        params.append(run_id)
    clause = "".join(f" AND ({term})" for term in where)
    db = await _dbcore.get_db(read_only=True)
    try:
        if history_offset is not None:
            cursor = await db.execute(
                _HISTORY + clause + " ORDER BY p.id DESC LIMIT 51 OFFSET ?",  # nosec B608 - bound scope and page
                (*params, history_offset),
            )
            return rows_to_list(await cursor.fetchall())
        cursor = await db.execute(
            """SELECT p.id, p.revision, p.host_id, p.alert_id, e.run_id, p.expires_at, e.observed_at, h.group_id,
                      h.hostname, s.name AS job_name, s.version AS job_version, u.username AS requester,
                      f.owner_id, f.definition_json::jsonb->>'name' AS rule_name, p.plan_json,
                      COALESCE(a.metric, r.finding_code) AS metric, r.finding_code,
                      (SELECT json_agg(json_build_array(d.started_by_id, d.started_by))::text
                       FROM fix_events l JOIN diagnosis_runs d ON d.id = l.run_id
                       WHERE l.proposal_id = p.id AND d.host_id = p.host_id) AS starters"""
            + _LIVE + clause + " AND p.state = 'pending' ORDER BY p.id",  # nosec B608 - fixed predicates, bound values
            tuple(params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
