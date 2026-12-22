import { useMemo } from 'react';

import { useAuthStatus } from '@/api/auth';
import { pluginNavEntries, usePluginManifest } from '@/api/plugins';

import { buildVisibleNav, type TopItem } from './navItems';

/** The page list the signed-in user sees, with active plugins' pages: shared by the sidebar and the top bar. */
export function useVisibleNav(): TopItem[] {
  const { data: auth } = useAuthStatus();
  // Plugin pages (docs/plugin-development.md): one Plugins group, listing the
  // entries of every active plugin the user may use.
  const { data: pluginManifest } = usePluginManifest(Boolean(auth?.authenticated));

  return useMemo(
    () =>
      buildVisibleNav(
        {
          isAdmin: auth?.role === 'admin',
          access: new Set(auth?.feature_access ?? []),
          hidden: new Set(auth?.feature_visibility_hidden ?? []),
        },
        pluginNavEntries(pluginManifest),
      ),
    [auth?.role, auth?.feature_access, auth?.feature_visibility_hidden, pluginManifest],
  );
}
