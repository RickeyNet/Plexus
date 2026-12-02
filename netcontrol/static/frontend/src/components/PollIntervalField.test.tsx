import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import { PollIntervalField } from './PollIntervalField';

describe('PollIntervalField', () => {
  it('labels the field and says what an empty one uses', () => {
    const html = renderToStaticMarkup(
      <PollIntervalField id="pi" value="" onChange={() => {}} inherits="the global interval" />,
    );
    expect(html).toContain('<label class="form-label" for="pi">Poll interval (s)</label>');
    expect(html).toContain('Empty uses the global interval.');
    expect(html).toContain('aria-describedby="pi-help"');
    expect(html).toContain('aria-invalid="false"');
  });

  it('marks the field invalid and shows the message', () => {
    const html = renderToStaticMarkup(
      <PollIntervalField
        id="pi"
        value="10"
        onChange={() => {}}
        error="The poll interval must be at least 60 seconds."
        inherits="the global interval"
      />,
    );
    expect(html).toContain('aria-invalid="true"');
    expect(html).toContain('The poll interval must be at least 60 seconds.');
  });
});
