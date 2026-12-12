
import { type DependencyHost, useHostDependencies } from '@/api/hostDependencies';
import { DeviceLink } from '@/components/DeviceLink';

function HostLinks({ hosts }: { hosts: DependencyHost[] }) {
  return (
    <>
      {hosts.map((h, i) => (
        <span key={h.id}>
          {i > 0 && ', '}
          <DeviceLink hostId={h.id} name={h.hostname} address={h.ip_address} />
        </span>
      ))}
    </>
  );
}

function more(count: number): string {
  return count > 0 ? ` and ${count} you cannot see` : '';
}

/**
 * What the host depends on for the host down root cause (its own parents,
 * else its group's) and what depends on it. Nothing when neither is set.
 */
export function HostDependencies({ hostId }: { hostId: number }) {
  const q = useHostDependencies(hostId);
  const d = q.data;
  if (!d) return null;
  const parents = d.effective === 'host' ? d.parents : d.group_parents;
  const hiddenParents = d.effective === 'host' ? d.hidden_parents : d.hidden_group_parents;
  const dependants = d.dependants.length + d.hidden_dependants;
  const groups = d.dependant_groups.length + d.hidden_dependant_groups;
  if (!d.effective && dependants === 0 && groups === 0) return null;
  return (
    <div className="text-muted" style={{ fontSize: '0.9em' }}>
      {d.effective && (
        <div>
          Depends on <HostLinks hosts={parents} />
          {more(hiddenParents)}
          {d.effective === 'group' && " (its group's)"}: reported unreachable behind them when they are all down.
        </div>
      )}
      {(dependants > 0 || groups > 0) && (
        <div>
          {dependants > 0 && (
            <>
              Hosts that depend on it: <HostLinks hosts={d.dependants} />
              {more(d.hidden_dependants)}.{' '}
            </>
          )}
          {groups > 0 && (
            <>
              Groups whose hosts depend on it: {d.dependant_groups.map((g) => g.name).join(', ')}
              {more(d.hidden_dependant_groups)}.
            </>
          )}
        </div>
      )}
    </div>
  );
}
