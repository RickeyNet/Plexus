// The user a traced flow is from (a user name or an email), as Topology Path
// Mode, the Reachability sweep and the Software page's feed connectivity
// check ask for it. The server
// checks the same (netcontrol/integrations/pathtrace/source_user.py).

/** The longest source user the server takes (source_user.MAX_SOURCE_USER_CHARS). */
export const SOURCE_USER_MAX_CHARS = 128;

/** Why the source user cannot be sent, or null: empty (the user connected at the address, if any, else none) or a name or email. */
export function sourceUserError(text: string): string | null {
  const chars = [...text.trim()];
  if (chars.length > SOURCE_USER_MAX_CHARS) return `Enter at most ${SOURCE_USER_MAX_CHARS} characters.`;
  const control = chars.some((char) => {
    const code = char.codePointAt(0) ?? 0;
    return code < 0x20 || (code >= 0x7f && code <= 0x9f);
  });
  return control ? 'Enter a user name or email without control characters.' : null;
}

/** ` as user svc-plexus@example.com`, or '' without a user. */
export function asUserText(user: string | null | undefined): string {
  const name = (user ?? '').trim();
  return name ? ` as user ${name}` : '';
}
