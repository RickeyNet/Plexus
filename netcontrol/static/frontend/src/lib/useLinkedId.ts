// A link to one record as `?<name>=<id>`: the id while the parameter is in the
// URL, and `clear` to drop it when the record is closed.
import { useCallback } from 'react';
import { useSearchParams } from 'react-router';

export function useLinkedId(name: string): [number | null, () => void] {
  const [params, setParams] = useSearchParams();
  const raw = params.get(name);
  const id = raw && /^[1-9]\d*$/.test(raw) ? Number(raw) : null;
  const clear = useCallback(() => {
    setParams(
      (current) => {
        if (!current.has(name)) return current;
        const next = new URLSearchParams(current);
        next.delete(name);
        return next;
      },
      { replace: true },
    );
  }, [name, setParams]);
  return [id, clear];
}
