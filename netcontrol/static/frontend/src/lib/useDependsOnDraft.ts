import { useState } from 'react';

import {
  type DependencyHost,
  useGroupDependencies,
  useHostDependencies,
  useSaveDependencies,
} from '@/api/hostDependencies';

import { parentsChanged } from './dependsOn';

/**
 * The "Depends on" parents of a host or group being edited: loads the saved
 * ones (none for a new object), keeps the edit, and saves it once the
 * object itself is saved (``save`` returns an error text or null).
 */
export function useDependsOnDraft(kind: 'host' | 'group', id: number | null) {
  const hostQ = useHostDependencies(kind === 'host' ? id : null);
  const groupQ = useGroupDependencies(kind === 'group' ? id : null);
  const savedRows: DependencyHost[] = (kind === 'host' ? hostQ.data?.parents : groupQ.data?.parents) ?? [];
  const saved = savedRows.map((p) => p.id);
  const [edited, setEdited] = useState<number[] | null>(null);
  const value = edited ?? saved;
  const dirty = edited !== null && parentsChanged(saved, edited);
  const saveDependencies = useSaveDependencies();
  const save = async (ownerId: number): Promise<string | null> => {
    try {
      await saveDependencies({ kind, id: ownerId }, value);
      return null;
    } catch (err) {
      return (err as Error).message;
    }
  };
  const groupParents: DependencyHost[] = kind === 'host' ? (hostQ.data?.group_parents ?? []) : [];
  return { value, setValue: setEdited, dirty, save, savedRows, groupParents };
}
