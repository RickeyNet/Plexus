import type { FormEvent, ReactElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import { ModalActions } from './ModalActions';
import { ModalForm } from './ModalForm';

type FormProps = { onSubmit: (event: FormEvent) => void };

/** Calls the `onSubmit` the rendered `<form>` was given, as the browser does on Enter. */
function submit(form: ReactElement) {
  const rendered = (form.type as (props: unknown) => ReactElement<FormProps>)(form.props);
  const event = { preventDefault: vi.fn() };
  rendered.props.onSubmit(event as unknown as FormEvent);
  return event;
}

describe('ModalForm', () => {
  it('runs the action on submit and keeps the page from reloading', () => {
    const onSubmit = vi.fn();
    const event = submit(
      <ModalForm id="f" onSubmit={onSubmit}>
        <input />
      </ModalForm>,
    );
    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(event.preventDefault).toHaveBeenCalledTimes(1);
  });

  it('does not run the action while disabled', () => {
    const onSubmit = vi.fn();
    const event = submit(
      <ModalForm id="f" onSubmit={onSubmit} disabled>
        <input />
      </ModalForm>,
    );
    expect(onSubmit).not.toHaveBeenCalled();
    expect(event.preventDefault).toHaveBeenCalledTimes(1);
  });
});

describe('ModalActions', () => {
  const primary = (html: string) => /<button ([^>]*)>Save<\/button>/.exec(html)?.[1] ?? '';

  it('ties the primary button to a form when given its id', () => {
    const attrs = primary(renderToStaticMarkup(<ModalActions onClose={() => {}} primaryLabel="Save" formId="f" />));
    expect(attrs).toContain('type="submit"');
    expect(attrs).toContain('form="f"');
  });

  it('is a plain button when it runs the action itself', () => {
    const attrs = primary(
      renderToStaticMarkup(<ModalActions onClose={() => {}} primaryLabel="Save" onPrimary={() => {}} />),
    );
    expect(attrs).toContain('type="button"');
    expect(attrs).not.toContain('form=');
  });
});
