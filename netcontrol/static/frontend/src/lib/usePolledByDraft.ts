import { useState } from 'react';

import { useIsAdmin } from '@/api/auth';
import { useGroupPoller, useHostPoller, usePollerChoices, useSavePolledBy } from '@/api/remotePollers';

import { type PolledByValue, groupPolledByValue, parsePolledBy, polledByValue } from './remotePollers';

/**
 * The "Polled by" choice of a host or group being edited: loads the saved
 * one (a new host inherits its group's, a new group is central), keeps the
 * edit, and saves it once the object itself is saved (``save`` returns an
 * error text or null). Shown only once a remote poller exists; changed by
 * admins only (the poller receives the SNMP credentials).
 */
export function usePolledByDraft(kind: 'host' | 'group', id: number | null) {
  const choicesQ = usePollerChoices();
  const hostQ = useHostPoller(kind === 'host' ? id : null);
  const groupQ = useGroupPoller(kind === 'group' ? id : null);
  const canEdit = useIsAdmin();
  const saved: PolledByValue =
    kind === 'host'
      ? hostQ.data
        ? polledByValue(hostQ.data.mode, hostQ.data.poller_id)
        : 'inherit'
      : groupPolledByValue(groupQ.data?.poller_id);
  const [edited, setEdited] = useState<PolledByValue | null>(null);
  const value = edited ?? saved;
  const dirty = edited !== null && edited !== saved;
  const savePolledBy = useSavePolledBy();
  const save = async (ownerId: number): Promise<string | null> => {
    try {
      await savePolledBy({ kind, id: ownerId }, parsePolledBy(value));
      return null;
    } catch (err) {
      return (err as Error).message;
    }
  };
  const choices = choicesQ.data ?? [];
  const visible = choices.length > 0 || value.startsWith('poller:');
  const groupPollerId = kind === 'host' ? (hostQ.data?.group_poller_id ?? null) : null;
  return { value, setValue: setEdited, dirty, save, choices, canEdit, visible, groupPollerId };
}
