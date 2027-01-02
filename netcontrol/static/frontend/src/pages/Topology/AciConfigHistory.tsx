/** Search the saved policy objects of one fabric or compare two observations. */
import { useState } from "react";

import {
  type AciConfigObject, type AciConfigVersion, useAciConfigObjects, useAciConfigVersions,
} from "@/api/meraki";
import { ChangeDiff } from "@/components/ChangelogPanel";
import { EmptyState } from "@/components/EmptyState";
import { LoadingState } from "@/components/LoadingState";
import { Modal } from "@/components/Modal";
import { Pager } from "@/components/Pager";
import { QueryError } from "@/components/QueryError";
import { formatBackendDateTime } from "@/lib/datetime";
import { useDebouncedValue } from "@/lib/useDebouncedValue";
import { useFilterOffset } from "@/lib/useFilterOffset";

const PAGE_SIZE = 25;

export function AciConfigHistory({ orgRef, name }: { orgRef: number; name: string }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" className="btn btn-sm btn-secondary" onClick={() => setOpen(true)}>
        Config history
      </button>
      {open && (
        <Modal isOpen title={`Config history: ${name}`} size="large" onClose={() => setOpen(false)}>
          <History orgRef={orgRef} />
        </Modal>
      )}
    </>
  );
}

function History({ orgRef }: { orgRef: number }) {
  const history = useAciConfigVersions(orgRef);
  if (history.error) return <QueryError what="configuration history" query={history} />;
  if (!history.data) return <LoadingState text="Loading versions…" />;
  if (!history.data.versions.length) {
    return <EmptyState message="No versions yet." description="Collect the source and check for APIC read warnings." />;
  }
  return <VersionPicker orgRef={orgRef} versions={history.data.versions} />;
}

function VersionPicker({ orgRef, versions }: { orgRef: number; versions: AciConfigVersion[] }) {
  const [selected, setSelected] = useState(versions[0].id);
  const [base, setBase] = useState(versions[1]?.id ?? 0);
  const [search, setSearch] = useState("");
  const query = useDebouncedValue(search.trim());
  const version = versions.find(v => v.id === selected) ?? versions[0];
  const earlier = versions.filter(v => v.id < version.id);
  const compareTo = earlier.some(v => v.id === base) ? base : 0;
  const [offset, setOffset] = useFilterOffset([version.id, compareTo, query]);
  const result = useAciConfigObjects(orgRef, version.id, compareTo, query, offset, PAGE_SIZE);
  const option = (v: AciConfigVersion) => (
    <option key={v.id} value={v.id}>#{v.id} · {formatBackendDateTime(v.captured_at)}</option>
  );
  return (
    <div className="stack">
      <div style={{ display: "flex", flexWrap: "wrap", gap: "0.75rem" }}>
        <label className="form-label">
          Version
          <select className="form-input" value={version.id} onChange={e => {
            const id = Number(e.target.value);
            setSelected(id);
            setBase(versions.find(v => v.id < id)?.id ?? 0);
          }}>
            {versions.map(option)}
          </select>
        </label>
        <label className="form-label">
          Compare with
          <select className="form-input" value={compareTo} onChange={e => setBase(Number(e.target.value))}>
            <option value={0}>Show all objects</option>
            {earlier.map(option)}
          </select>
        </label>
      </div>
      <div className="text-muted">
        {version.object_count} objects · Last checked {formatBackendDateTime(version.checked_at)} · Secrets masked
      </div>
      <input className="form-input" type="search" aria-label="Search configuration" maxLength={256}
        placeholder="Search by tenant, object, value or APIC user" value={search}
        onChange={e => setSearch(e.target.value)} />
      {result.error ? <QueryError what="configuration objects" query={result} /> :
        !result.data ? <LoadingState text="Loading objects…" /> :
        !result.data.total ? <EmptyState compact message={query ? "No matching objects." :
          compareTo ? "No differences." : "No objects in this version."} /> :
        <>
          <Pager offset={offset} pageSize={PAGE_SIZE} total={result.data.total} onChange={setOffset}
            previousLabel="Previous" nextLabel="Next" />
          {result.data.objects.map(item => <ObjectDetails key={item.dn} item={item} />)}
        </>}
    </div>
  );
}

function ObjectDetails({ item }: { item: AciConfigObject }) {
  const { before, after, change, audit } = item;
  const fields = new Set([...Object.keys(before ?? {}), ...Object.keys(after ?? {})]);
  const changes = Object.fromEntries([...fields]
    .filter(field => before?.[field] !== after?.[field])
    .map(field => [field, { before: before?.[field], after: after?.[field] }]));
  return (
    <section style={{ overflowWrap: "anywhere" }}>
      <strong>{item.tenant ? `Tenant: ${item.tenant}` : "Fabric"} · {item.class}</strong>
      {change && <> · <span className="badge">{change}</span></>}
      <div><code>{item.dn}</code></div>
      {(change || audit.length > 0) && (
        <div className="text-muted">
          APIC user: {audit.map(a => `${a.user} (${formatBackendDateTime(a.created)})`).join(", ") || "Unknown"}
        </div>
      )}
      {change ? (
        <ChangeDiff change={{ action: before ? (after ? "update" : "delete") : "create", changes, before, after }} />
      ) : (
        <div>{Object.entries(after ?? {}).map(([key, value]) => `${key}: ${value}`).join(" · ")}</div>
      )}
    </section>
  );
}
