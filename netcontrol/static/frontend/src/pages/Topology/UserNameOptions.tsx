import { usePathUserSuggestions } from '@/api/meraki';
import { useDebouncedValue } from '@/lib/useDebouncedValue';

import { userNameOptions } from './paths';

/** The known users a User name box offers for the text typed in it, as the datalist `id`. */
export function UserNameOptions({ id, text }: { id: string; text: string }) {
  const query = usePathUserSuggestions(useDebouncedValue(text.trim()));
  return (
    <datalist id={id}>
      {userNameOptions(query.data?.items ?? []).map(({ value, label }) => (
        <option key={value} value={value} label={label} />
      ))}
    </datalist>
  );
}
