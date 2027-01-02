import { useState } from "react";

import { useSourceSchedule, useUpdateSourceSchedule } from "@/api/meraki";
import { Callout } from "@/components/Callout";
import { QueryError } from "@/components/QueryError";
import { parseBoundedInt } from "@/lib/numberInput";

/**
 * The schedule that collects every Meraki, Cato, Cisco FMC, Palo Alto
 * Panorama, Appgate SDP and OPNsense source on its own (administrators only). Each
 * source can opt out or set its own interval in its edit form.
 */
export function SourceScheduleBar() {
  const schedule = useSourceSchedule(true);
  const save = useUpdateSourceSchedule();
  const config = schedule.data?.config ?? null;
  const minMinutes = Math.round(
    (schedule.data?.min_interval_seconds ?? 300) / 60,
  );
  const maxMinutes = Math.round(
    (schedule.data?.max_interval_seconds ?? 86400) / 60,
  );

  const [enabled, setEnabled] = useState(true);
  // The field's raw text, so it can be cleared and retyped; an empty field
  // stands for the stored interval.
  const [minutesText, setMinutesText] = useState('60');
  const [saveError, setSaveError] = useState<string | null>(null);
  const [prevConfig, setPrevConfig] = useState(config);
  // Re-seed the editable fields when the stored schedule loads or changes.
  if (config !== prevConfig) {
    setPrevConfig(config);
    setEnabled(Boolean(config?.enabled));
    setMinutesText(String(Math.round((config?.interval_seconds ?? 3600) / 60)));
  }
  const minutes = parseBoundedInt(
    minutesText,
    minMinutes,
    maxMinutes,
    Math.round((config?.interval_seconds ?? 3600) / 60),
  );

  const dirty =
    config !== null &&
    (enabled !== config.enabled || minutes * 60 !== config.interval_seconds);

  const handleSave = async () => {
    setSaveError(null);
    try {
      await save.mutateAsync({ enabled, interval_seconds: minutes * 60 });
    } catch (err) {
      setSaveError(
        `Could not save the schedule: ${err instanceof Error ? err.message : String(err)}`,
      );
    }
  };

  if (schedule.error && !schedule.data) {
    return (
      <QueryError what="the collection schedule" query={schedule} />
    );
  }

  return (
    <div className="card card-sm">
      <div
        style={{
          display: "flex",
          gap: "1rem",
          alignItems: "center",
          flexWrap: "wrap",
        }}
      >
        <label
          style={{
            display: "flex",
            alignItems: "center",
            gap: "0.5rem",
            margin: 0,
          }}
        >
          <input
            type="checkbox"
            checked={enabled}
            disabled={!config}
            onChange={(e) => setEnabled(e.target.checked)}
          />
          Auto-collect sources
        </label>
        <label
          style={{
            display: "flex",
            alignItems: "center",
            gap: "0.5rem",
            margin: 0,
          }}
        >
          Every
          <input
            className="form-input"
            type="number"
            style={{ width: "6rem" }}
            min={minMinutes}
            max={maxMinutes}
            value={minutesText}
            disabled={!config}
            onChange={(e) => setMinutesText(e.target.value)}
          />
          minutes
        </label>
        <button
          type="button"
          className="btn btn-secondary btn-sm"
          disabled={!dirty || save.isPending}
          onClick={handleSave}
        >
          {save.isPending ? "Saving…" : "Save Schedule"}
        </button>
      </div>
      {saveError && <Callout tone="danger">{saveError}</Callout>}
      <div
        className="text-muted"
        style={{ fontSize: "0.85em", marginTop: "0.4rem" }}
      >
        Collects every Meraki, Cato, Cisco FMC, Palo Alto Panorama, Appgate
        SDP, OPNsense, VMware vSphere, F5 BIG-IP, Cisco ACI and Cisco Catalyst SD-WAN source that has an API key or password, one at a time, once its
        interval has passed since its last collection (Collect Now restarts the
        clock). {minMinutes} to {maxMinutes} minutes; a source can turn this off
        or set its own interval in its Edit form. Cisco ACI faults are polled
        separately under Monitoring &gt; Configure &gt; Rules. AWS, Azure and GCP discovery
        is scheduled under Cloud Visibility.
      </div>
    </div>
  );
}
