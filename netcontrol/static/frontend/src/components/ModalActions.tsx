import { BusyButton } from './BusyButton';

interface ModalActionsBase {
  onClose: () => void;
  primaryLabel: string;
  primaryDisabled?: boolean;
  /** The primary action is in flight: spinner, disabled, `aria-busy`. */
  primaryBusy?: boolean;
  /** Replaces the primary label while busy ("Saving…"). */
  primaryBusyLabel?: string;
  /** Defaults to "Cancel"; "Close" once the dialog's work is partly done and kept. */
  cancelLabel?: string;
}

/**
 * Either `onPrimary` (the button runs the action) or `formId` (the button
 * submits that form, so Enter in one of its fields does the same; the action
 * is the form's `onSubmit`, see `ModalForm`).
 */
export type ModalActionsProps = ModalActionsBase &
  ({ onPrimary: () => void; formId?: undefined } | { formId: string; onPrimary?: undefined });

/**
 * The standard two-button modal footer: Cancel, then the primary action.
 * Pass it as a `<Modal>`'s `footer`.
 */
export function ModalActions({
  onClose,
  primaryLabel,
  primaryDisabled,
  primaryBusy = false,
  primaryBusyLabel,
  cancelLabel = 'Cancel',
  onPrimary,
  formId,
}: ModalActionsProps) {
  return (
    <>
      <button type="button" className="btn btn-secondary" onClick={onClose}>
        {cancelLabel}
      </button>
      <BusyButton
        type={formId ? 'submit' : 'button'}
        form={formId}
        className="btn btn-primary"
        busy={primaryBusy}
        busyLabel={primaryBusyLabel}
        disabled={primaryDisabled}
        onClick={onPrimary}
      >
        {primaryLabel}
      </BusyButton>
    </>
  );
}
