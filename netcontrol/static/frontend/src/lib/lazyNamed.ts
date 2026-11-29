import { type ComponentType, lazy, type LazyExoticComponent } from 'react';

// React.lazy takes any component type; the props are checked where it renders.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type AnyComponent = ComponentType<any>;

/**
 * The named export of a loaded module as the `{ default }` React.lazy wants.
 * Throws when the module lacks it (a renamed export), so the route
 * ErrorBoundary names the export instead of React reporting an invalid
 * element type.
 */
export function namedDefault<T>(module: object, name: string): { default: T } {
  const component = (module as Record<string, unknown>)[name];
  if (component === undefined) throw new Error(`Lazy module has no export named "${name}"`);
  return { default: component as T };
}

/**
 * React.lazy for a named export: the component's chunk is fetched the first
 * time it renders, inside the nearest Suspense. A chunk that fails to load
 * (stale deploy) reaches the route ErrorBoundary in App. Pass the same
 * `import()` specifier everywhere the module is loaded, so Vite emits one
 * chunk for it.
 */
export function lazyNamed<K extends string, M extends Record<K, AnyComponent>>(
  load: () => Promise<M>,
  name: K,
): LazyExoticComponent<M[K]> {
  return lazy(() => load().then((m) => namedDefault<M[K]>(m, name)));
}
