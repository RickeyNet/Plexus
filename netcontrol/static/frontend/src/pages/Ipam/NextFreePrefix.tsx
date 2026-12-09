import { type FormEvent, useId, useState } from 'react';

import { type NextPrefixLookup, useDefineNextPrefix, useNextPrefix } from '@/api/ipam';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { LoadingState } from '@/components/LoadingState';
import { blockLengthError, defaultBlockLength } from '@/lib/ipamModel';
import { serverFieldErrors } from '@/lib/serverFieldErrors';
import { useDebouncedValue } from '@/lib/useDebouncedValue';

/**
 * The next free subnet of an aggregate or a parent range: the free blocks a
 * lookup found (shared with the Define Subnet modal), and the aggregate
 * panel's section that finds them and, for admins, defines the first.
 */

// How many free blocks a lookup lists: the one Define takes and a few after it.
const SHOWN = 4;
// The server fields the aggregate form shows under its own inputs; any other failure is a callout.
const FORM_FIELDS = ['length', 'vrf', 'description'];

/** The first free blocks `lookup` finds; `hint` while there is nothing to look up. */
export function NextFreeBlocks({ lookup, hint }: { lookup: Omit<NextPrefixLookup, 'count'> | null; hint: string }) {
  const q = useNextPrefix(lookup && { ...lookup, count: SHOWN });
  if (lookup === null) return <div className="text-muted">{hint}</div>;
  if (q.isError && !q.data) return <FieldError>{q.error.message}</FieldError>;
  if (q.isPending) return <LoadingState variant="inline" text="Finding free blocks…" />;
  const [first, ...after] = q.data.prefixes;
  if (!first) {
    return (
      <div role="status">
        No free /{q.data.length} is left in {q.data.parent}.
      </div>
    );
  }
  return (
    <div role="status">
      <div>
        <strong>Next free:</strong> <code>{first}</code>
      </div>
      {after.length > 0 && <div className="text-muted">Then {after.join(', ')}</div>}
    </div>
  );
}

/**
 * The next free blocks of an aggregate for a chosen prefix length: every
 * subnet IPAM knows inside it takes space, of any VRF. Admins define the
 * first one as a Plexus subnet in one step; others see the suggestion only.
 */
export function AggregateNextFree({ aggregate, canDefine }: { aggregate: { id: number; prefix: string }; canDefine: boolean }) {
  const id = useId();
  const define = useDefineNextPrefix();
  const [length, setLength] = useState(() => String(defaultBlockLength(aggregate.prefix) ?? ''));
  const [vrf, setVrf] = useState('');
  const [description, setDescription] = useState('');
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [defined, setDefined] = useState<string | null>(null);
  const settled = useDebouncedValue(length);
  const lengthError = blockLengthError(aggregate.prefix, length);
  const lookup =
    blockLengthError(aggregate.prefix, settled) === null
      ? { aggregate_id: aggregate.id, length: Number(settled) }
      : null;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!canDefine || lengthError) return;
    setFailure(null);
    setDefined(null);
    setErrors({});
    try {
      const made = await define.mutateAsync({
        aggregate_id: aggregate.id,
        length: Number(length),
        vrf: vrf.trim(),
        description: description.trim(),
      });
      setDefined(made.prefix.subnet);
    } catch (err) {
      const fields = serverFieldErrors(err);
      setErrors(fields);
      if (!FORM_FIELDS.some((k) => fields[k])) setFailure((err as Error).message);
    }
  };

  return (
    <section aria-label="Next free subnet">
      <div style={{ fontWeight: 600, marginBottom: '0.45rem' }}>Next free subnet</div>
      <form onSubmit={submit} className="stack stack-sm">
        {failure && <Callout tone="danger">{failure}</Callout>}
        {defined && <Callout tone="success">Defined {defined} as a Plexus subnet.</Callout>}
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-length`}>
            Prefix length
          </label>
          <input
            id={`${id}-length`}
            className="form-input"
            type="number"
            style={{ width: '8rem' }}
            value={length}
            onChange={(e) => {
              setLength(e.target.value);
              setErrors((prev) => ({ ...prev, length: '' }));
            }}
            aria-invalid={!!(lengthError || errors.length)}
            aria-describedby={`${id}-length-error`}
          />
          <FieldError id={`${id}-length-error`}>{lengthError || errors.length}</FieldError>
        </div>
        <NextFreeBlocks lookup={lookup} hint="Choose a prefix length to see the next free blocks." />
        {canDefine ? (
          <>
            <div className="form-group">
              <label className="form-label" htmlFor={`${id}-vrf`}>
                VRF <span className="text-muted">(optional)</span>
              </label>
              <input
                id={`${id}-vrf`}
                className="form-input"
                value={vrf}
                maxLength={120}
                placeholder="global"
                onChange={(e) => {
                  setVrf(e.target.value);
                  setErrors((prev) => ({ ...prev, vrf: '' }));
                }}
                aria-invalid={!!errors.vrf}
              />
              <FieldError>{errors.vrf}</FieldError>
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor={`${id}-description`}>
                Description <span className="text-muted">(optional)</span>
              </label>
              <input
                id={`${id}-description`}
                className="form-input"
                value={description}
                maxLength={255}
                onChange={(e) => {
                  setDescription(e.target.value);
                  setErrors((prev) => ({ ...prev, description: '' }));
                }}
                aria-invalid={!!errors.description}
              />
              <FieldError>{errors.description}</FieldError>
            </div>
            <div>
              <BusyButton
                type="submit"
                className="btn btn-sm btn-primary"
                busy={define.isPending}
                busyLabel="Defining…"
                disabled={!!lengthError}
              >
                Define next free /{lengthError ? '…' : length}
              </BusyButton>
            </div>
          </>
        ) : (
          <div className="text-muted">An admin can define it as a subnet.</div>
        )}
      </form>
    </section>
  );
}
