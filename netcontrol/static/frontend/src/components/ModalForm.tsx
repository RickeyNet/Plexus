import type { FormHTMLAttributes, ReactNode } from 'react';

export interface ModalFormProps extends Omit<FormHTMLAttributes<HTMLFormElement>, 'onSubmit' | 'id'> {
  /** From `useId()`; give the same id to the footer's submit button (`<ModalActions formId>` or `form={id}`). */
  id: string;
  /** The primary action. Not called while `disabled`. */
  onSubmit: () => void;
  /**
   * What disables the footer's primary button (not valid yet, a save in
   * flight). Enter in a field submits the form whatever the button's state,
   * so the same condition is checked here.
   */
  disabled?: boolean;
  children: ReactNode;
}

/**
 * The fields of a modal as a form, so Enter in a field runs the primary
 * action like a click on the footer's button does. Every other button
 * inside it needs `type="button"`, or it submits too.
 */
export function ModalForm({ id, onSubmit, disabled = false, children, ...rest }: ModalFormProps) {
  return (
    <form
      {...rest}
      id={id}
      // The messages of the fields come from the page, not the browser's bubbles.
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        if (!disabled) onSubmit();
      }}
    >
      {children}
    </form>
  );
}
