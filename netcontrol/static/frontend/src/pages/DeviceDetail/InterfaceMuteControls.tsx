import type { InterfaceChoice } from '@/api/monitoring';
import { BusyButton } from '@/components/BusyButton';
import { formatCount } from '@/lib/formatCount';

import { isMuted, leftOutText, MUTE_TITLE, UNMUTE_TITLE } from './interfaceMute';
import type { InterfaceMute } from './useInterfaceMute';

/** The one-click Mute or Unmute of a row. */
export function MuteButton({ choice, mute }: { choice: InterfaceChoice; mute: InterfaceMute }) {
  const muted = isMuted(choice);
  return (
    <BusyButton
      className="btn btn-sm btn-secondary"
      busy={mute.isSaving(choice.name)}
      disabled={mute.busy}
      title={muted ? UNMUTE_TITLE : MUTE_TITLE}
      aria-label={`${muted ? 'Unmute' : 'Mute'} ${choice.name}`}
      onClick={() => void mute.apply(muted ? 'rules' : 'never', [choice], choice.name)}
    >
      {muted ? 'Unmute' : 'Mute'}
    </BusyButton>
  );
}

/** A row's tickbox; an empty cell for a row without a polling choice. */
export function MuteTickTd({ choice, mute }: { choice: InterfaceChoice | undefined; mute: InterfaceMute }) {
  return (
    <td>
      {choice && (
        <input
          type="checkbox"
          aria-label={`Select ${choice.name}`}
          checked={mute.isTicked(choice.name)}
          disabled={mute.busy}
          onChange={(e) => mute.tick([choice.name], e.target.checked)}
        />
      )}
    </td>
  );
}

/** Above the tables: the actions on the ticked interfaces, and what the last one did with its Undo.
 *  `shown`: the names of the rows the search left, which "Select all shown" ticks. */
export function MuteBar({ shown, mute }: { shown: string[]; mute: InterfaceMute }) {
  const { done, toMute, toUnmute, tickedCount } = mute;
  return (
    <>
      {done && (
        <div className="card card-sm toolbar" role="status">
          <span>
            {done.message}
            {done.leftOut.length > 0 && ` ${leftOutText(done.leftOut)}`}
          </span>
          {done.leftOut.length > 0 && (
            <BusyButton
              className="btn btn-sm btn-secondary"
              busy={mute.barSaving}
              disabled={mute.busy}
              title="Monitor whatever the rules say. Applies from the next poll."
              onClick={() => void mute.alwaysLeftOut()}
            >
              Set to Always
            </BusyButton>
          )}
          {done.undo.length > 0 && (
            <BusyButton className="btn btn-sm btn-secondary" busy={mute.undoing} onClick={() => void mute.takeBack()}>
              Undo
            </BusyButton>
          )}
          <button type="button" className="btn btn-sm btn-ghost" onClick={mute.dismiss}>
            Dismiss
          </button>
        </div>
      )}
      <div className="toolbar">
        <label style={{ display: 'flex', alignItems: 'center', gap: '0.35rem' }}>
          <input
            type="checkbox"
            checked={shown.length > 0 && shown.every(mute.isTicked)}
            disabled={!shown.length || mute.busy}
            onChange={(e) => mute.tick(shown, e.target.checked)}
          />
          Select all shown
        </label>
        {tickedCount > 0 && (
          <>
            <span className="text-muted">{formatCount(tickedCount)} selected</span>
            {toMute.length > 0 && (
              <BusyButton
                className="btn btn-sm btn-secondary"
                busy={mute.barSaving}
                disabled={mute.busy}
                title={MUTE_TITLE}
                onClick={() => void mute.apply('never', toMute)}
              >
                Mute {formatCount(toMute.length)}
              </BusyButton>
            )}
            {toUnmute.length > 0 && (
              <BusyButton
                className="btn btn-sm btn-secondary"
                busy={mute.barSaving}
                disabled={mute.busy}
                title={UNMUTE_TITLE}
                onClick={() => void mute.apply('rules', toUnmute)}
              >
                Unmute {formatCount(toUnmute.length)}
              </BusyButton>
            )}
            <button type="button" className="btn btn-sm btn-ghost" onClick={mute.clear}>
              Clear selection
            </button>
          </>
        )}
      </div>
    </>
  );
}
