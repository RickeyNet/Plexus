import { useState } from 'react';

import { TextField } from './FormFields';
import { parseSkipTypes } from './skipTypes';

/**
 * The interface types left out of the poll, typed as ifType numbers
 * separated by commas. The text is kept as typed; the list sent is its
 * numbers (remount with a `key` to reset it to a saved value).
 */
export function SkipTypesField({ value, onChange }: { value: number[]; onChange: (v: number[]) => void }) {
  const [text, setText] = useState(value.join(', '));
  return (
    <TextField
      label="Interface types (ifType numbers)"
      value={text}
      onChange={(v) => {
        setText(v);
        onChange(parseSkipTypes(v));
      }}
      placeholder="24, 135"
      help="Comma-separated interface type numbers, such as 24 (loopback), 131 (tunnel), 135 (VLAN subinterface), 53 (virtual)."
      wide
    />
  );
}
