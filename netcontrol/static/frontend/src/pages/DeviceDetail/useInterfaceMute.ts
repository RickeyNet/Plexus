import { useState } from 'react';

import {
  useSetDownInterfaces,
  useUndoDownInterfaces,
  type DownInterfaceUndo,
} from '@/api/downInterfaces';
import type { InterfaceChoice } from '@/api/monitoring';
import { useDialogs } from '@/components/DialogProvider-context';
import { undoResult } from '@/pages/Monitoring/downInterfaces';

import { isMuted, muteResult, stillLeftOut, type LeftOut, type MuteAction } from './interfaceMute';

interface Done {
  hostId: number;
  message: string;
  undo: DownInterfaceUndo[];
  leftOut: LeftOut[];
}

export type InterfaceMute = ReturnType<typeof useInterfaceMute>;

/**
 * Muting of one device's interfaces, one or the ticked ones at once, with Undo.
 * Saved by the bulk choice of Monitoring > Interfaces down, which keeps each
 * interface's bandwidth.
 */
export function useInterfaceMute(hostId: number | null, choices: readonly InterfaceChoice[]) {
  const { alert } = useDialogs();
  const setChoice = useSetDownInterfaces();
  const undo = useUndoDownInterfaces();
  const [picked, setPicked] = useState({ hostId, names: new Set<string>() });
  const [done, setDone] = useState<Done | null>(null);
  /** The row whose own button started the latest save; null for one started above the tables. */
  const [row, setRow] = useState<{ hostId: number; name: string } | null>(null);
  const names = picked.hostId === hostId ? picked.names : new Set<string>();
  const ticked = choices.filter((c) => names.has(c.name));

  async function apply(action: MuteAction, targets: readonly InterfaceChoice[], fromRow?: string) {
    if (hostId == null || !targets.length) return;
    setRow(fromRow === undefined ? null : { hostId, name: fromRow });
    const sent = targets.map((c) => c.name);
    try {
      const result = await setChoice.mutateAsync({
        action,
        interfaces: sent.map((if_name) => ({ host_id: hostId, if_name })),
      });
      setDone({
        hostId,
        message: muteResult(action, sent, result.changed),
        undo: result.undo,
        leftOut: action === 'rules' ? stillLeftOut(targets) : [],
      });
      setPicked({ hostId, names: new Set() });
    } catch (e) {
      void alert({ message: (e as Error).message, variant: 'error' });
    }
  }

  return {
    /** A save or an Undo is running: every action waits for it. */
    busy: setChoice.isPending || undo.isPending,
    /** A save started above the tables is running. */
    barSaving: setChoice.isPending && !row,
    /** The row's own button started the running save. */
    isSaving: (name: string) => setChoice.isPending && row?.hostId === hostId && row.name === name,
    undoing: undo.isPending,
    done: done && done.hostId === hostId ? done : null,
    isTicked: (name: string) => names.has(name),
    tick: (changed: readonly string[], on: boolean) => {
      const next = new Set(names);
      for (const name of changed) {
        if (on) next.add(name);
        else next.delete(name);
      }
      setPicked({ hostId, names: next });
    },
    clear: () => setPicked({ hostId, names: new Set() }),
    /** The ticked interfaces each action would change. */
    toMute: ticked.filter((c) => !isMuted(c)),
    toUnmute: ticked.filter(isMuted),
    tickedCount: ticked.length,
    apply,
    alwaysLeftOut: () => {
      const wanted = new Set(done?.leftOut.map((i) => i.name));
      return apply('always', choices.filter((c) => wanted.has(c.name)));
    },
    takeBack: async () => {
      if (!done) return;
      try {
        const result = await undo.mutateAsync(done.undo);
        setDone({ hostId: done.hostId, message: undoResult(result.restored, result.left), undo: [], leftOut: [] });
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    },
    dismiss: () => setDone(null),
  };
}
