/**
 * Where a retired path's redirect (`PathRedirect`) goes: `to`'s path, its
 * own query parameters followed by those of the old link that `to` does not
 * set, and the old link's hash, else `to`'s. With a plain `to` this is the
 * old link's query and hash as they were.
 */
export function redirectTarget(
  to: string,
  search: string,
  hash: string,
): { pathname: string; search: string; hash: string } {
  const hashAt = to.indexOf('#');
  const ownHash = hashAt >= 0 ? to.slice(hashAt) : '';
  const beforeHash = hashAt >= 0 ? to.slice(0, hashAt) : to;
  const queryAt = beforeHash.indexOf('?');
  const pathname = queryAt >= 0 ? beforeHash.slice(0, queryAt) : beforeHash;
  const ownQuery = queryAt >= 0 ? beforeHash.slice(queryAt + 1) : '';
  if (!ownQuery) return { pathname, search, hash: hash || ownHash };
  const params = new URLSearchParams(ownQuery);
  new URLSearchParams(search).forEach((value, key) => {
    if (!params.has(key)) params.append(key, value);
  });
  return { pathname, search: `?${params.toString()}`, hash: hash || ownHash };
}
