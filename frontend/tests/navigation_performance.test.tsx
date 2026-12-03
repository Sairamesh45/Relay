import React, { lazy } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { AppLayout } from '../src/components/layout/AppLayout';
import { Sidebar } from '../src/components/layout/Sidebar';
import { RequestExplorer } from '../src/pages/RequestExplorer';
import { api, apiCache, clearCache } from '../src/api/client';
import * as pageLoaderModule from '../src/routes/pageLoaders';

vi.mock('../src/context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 'user-1', email: 'user@example.com', fullName: 'Test User' },
    isLoading: false,
    signOut: vi.fn(),
  }),
}));

describe('dashboard navigation performance', () => {
  beforeEach(() => {
    clearCache();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it('keeps the dashboard layout visible while a lazy page chunk is loading', () => {
    const PendingPage = lazy(() => new Promise<{ default: React.ComponentType }>(() => undefined));

    render(
      <MemoryRouter initialEntries={['/app/pending']}>
        <Routes>
          <Route path="/app" element={<AppLayout />}>
            <Route path="pending" element={<PendingPage />} />
          </Route>
        </Routes>
      </MemoryRouter>
    );

    expect(screen.getByRole('navigation', { name: /application navigation/i })).toBeInTheDocument();
    expect(screen.getByText('Overview')).toBeInTheDocument();
    expect(screen.getByTestId('dashboard-content-loading')).toBeInTheDocument();
  });

  it('reuses one route import promise across repeated navigation intent', () => {
    const first = pageLoaderModule.prefetchDashboardRoute('/app/docs');
    const second = pageLoaderModule.prefetchDashboardRoute('/app/docs');

    expect(first).toBeDefined();
    expect(second).toBe(first);
    expect(pageLoaderModule.prefetchDashboardRoute('/not-a-dashboard-route')).toBeUndefined();
  });

  it('prefetches dashboard routes on both hover and keyboard focus intent', () => {
    const prefetchSpy = vi.spyOn(pageLoaderModule, 'prefetchDashboardRoute');
    render(
      <MemoryRouter initialEntries={['/app/overview']}>
        <Sidebar />
      </MemoryRouter>
    );

    const modelsLink = screen.getByRole('link', { name: 'Models' });
    fireEvent.mouseEnter(modelsLink);
    fireEvent.focus(modelsLink);

    expect(prefetchSpy).toHaveBeenCalledTimes(2);
    expect(prefetchSpy).toHaveBeenNthCalledWith(1, '/app/models');
    expect(prefetchSpy).toHaveBeenNthCalledWith(2, '/app/models');
  });

  it('hydrates Request Explorer from cache and revalidates without a full loading state', async () => {
    apiCache.set('GET:/usage/requests?limit=100', {
      data: {
        logs: [
          {
            id: 'cached-request',
            created_at: '2026-12-03T10:00:00Z',
            virtual_api_key_name: 'cached-key',
            provider_model_id: 'cached-model',
            latency_ms: 21,
            status_code: 200,
          },
        ],
      },
      timestamp: Date.now(),
      staleAt: Date.now() + 1_000,
      expiresAt: Date.now() + 60_000,
    });

    let resolveRefresh!: (value: any) => void;
    const refreshPromise = new Promise((resolve) => {
      resolveRefresh = resolve;
    });
    const requestSpy = vi.spyOn(api.usage, 'requests').mockReturnValue(refreshPromise as any);

    render(
      <MemoryRouter>
        <RequestExplorer />
      </MemoryRouter>
    );

    expect(screen.getByText('cached-key')).toBeInTheDocument();
    expect(screen.getAllByText('cached-model').length).toBeGreaterThan(0);
    expect(screen.queryByText('Loading request logs...')).not.toBeInTheDocument();
    expect(requestSpy).toHaveBeenCalledWith({ limit: 100 }, true);

    resolveRefresh({
      logs: [
        {
          id: 'fresh-request',
          created_at: '2026-12-03T10:01:00Z',
          virtual_api_key_name: 'fresh-key',
          provider_model_id: 'fresh-model',
          latency_ms: 18,
          status_code: 200,
        },
      ],
    });

    await waitFor(() => expect(screen.getByText('fresh-key')).toBeInTheDocument());
  });

  it('does not overlap polling with an in-flight Request Explorer refresh', async () => {
    vi.useFakeTimers();
    let resolveRequest!: (value: any) => void;
    const pendingRequest = new Promise((resolve) => {
      resolveRequest = resolve;
    });
    const requestSpy = vi.spyOn(api.usage, 'requests').mockReturnValue(pendingRequest as any);

    render(
      <MemoryRouter>
        <RequestExplorer />
      </MemoryRouter>
    );

    expect(requestSpy).toHaveBeenCalledTimes(1);
    act(() => {
      vi.advanceTimersByTime(30_000);
    });
    expect(requestSpy).toHaveBeenCalledTimes(1);

    await act(async () => {
      resolveRequest({ logs: [] });
      await pendingRequest;
    });
  });
});
