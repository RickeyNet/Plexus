import { Navigate, useLocation } from 'react-router';

/**
 * A retired path's route element: replaces the location with `to`, keeping
 * the query string and hash of the old link (`<Navigate to>` alone drops
 * them). For a page or tab that moved, so bookmarks and links with filters
 * still land on the same view.
 */
export function PathRedirect({ to }: { to: string }) {
  const { search, hash } = useLocation();
  return <Navigate to={{ pathname: to, search, hash }} replace />;
}
