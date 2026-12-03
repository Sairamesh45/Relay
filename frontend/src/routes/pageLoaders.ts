import { lazy } from 'react';

// Keep route imports in one place so React.lazy and navigation-intent prefetching
// share the exact same module promise and browser cache entry.
export const pageLoaders = {
  landing: async () => ({ default: (await import('@/pages/Landing')).Landing }),
  auth: async () => ({ default: (await import('@/pages/Auth')).Auth }),
  overview: () => import('@/pages/Overview'),
  providers: () => import('@/pages/Providers'),
  models: () => import('@/pages/Models'),
  keys: () => import('@/pages/Keys'),
  requests: () => import('@/pages/RequestExplorer'),
  analytics: () => import('@/pages/Analytics'),
  reliability: () => import('@/pages/Reliability'),
  settings: () => import('@/pages/Settings'),
  docs: () => import('@/pages/Docs'),
};

export const LazyPages = {
  Landing: lazy(pageLoaders.landing),
  Auth: lazy(pageLoaders.auth),
  Overview: lazy(pageLoaders.overview),
  Providers: lazy(pageLoaders.providers),
  Models: lazy(pageLoaders.models),
  Keys: lazy(pageLoaders.keys),
  RequestExplorer: lazy(pageLoaders.requests),
  Analytics: lazy(pageLoaders.analytics),
  Reliability: lazy(pageLoaders.reliability),
  Settings: lazy(pageLoaders.settings),
  Docs: lazy(pageLoaders.docs),
};

const dashboardLoaders: Record<string, () => Promise<unknown>> = {
  '/app/overview': pageLoaders.overview,
  '/app/providers': pageLoaders.providers,
  '/app/models': pageLoaders.models,
  '/app/keys': pageLoaders.keys,
  '/app/requests': pageLoaders.requests,
  '/app/analytics': pageLoaders.analytics,
  '/app/reliability': pageLoaders.reliability,
  '/app/settings': pageLoaders.settings,
  '/app/docs': pageLoaders.docs,
};

const prefetchedRoutes = new Map<string, Promise<unknown>>();

/** Prefetch a dashboard route once when the user signals navigation intent. */
export function prefetchDashboardRoute(path: string): Promise<unknown> | undefined {
  const loader = dashboardLoaders[path];
  if (!loader) return undefined;

  const existing = prefetchedRoutes.get(path);
  if (existing) return existing;

  const promise = loader();
  prefetchedRoutes.set(path, promise);
  return promise;
}
