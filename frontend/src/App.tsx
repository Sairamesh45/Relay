import React, { Suspense } from 'react';
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom';
import { GoogleOAuthProvider } from '@react-oauth/google';
import { Analytics as VercelAnalytics } from '@vercel/analytics/react';
import { SpeedInsights } from '@vercel/speed-insights/react';
import { AuthProvider } from '@/context/AuthContext';
import { ToastProvider } from '@/context/ToastContext';
import { AppLayout } from '@/components/layout/AppLayout';
import { LazyPages } from '@/routes/pageLoaders';

const googleClientId =
  import.meta.env.VITE_GOOGLE_CLIENT_ID || 'dummy-google-client-id';

const PublicRouteFallback = () => <div className="min-h-screen bg-marshmallow" />;

export const App: React.FC = () => {
  return (
    <GoogleOAuthProvider clientId={googleClientId}>
      <AuthProvider>
        <ToastProvider>
          <BrowserRouter>
            <Routes>
              <Route
                path="/"
                element={
                  <Suspense fallback={<PublicRouteFallback />}>
                    <LazyPages.Landing />
                  </Suspense>
                }
              />
              <Route
                path="/login"
                element={
                  <Suspense fallback={<PublicRouteFallback />}>
                    <LazyPages.Auth />
                  </Suspense>
                }
              />
              <Route path="/app" element={<AppLayout />}>
                <Route index element={<Navigate to="/app/overview" replace />} />
                <Route path="overview" element={<LazyPages.Overview />} />
                <Route path="providers" element={<LazyPages.Providers />} />
                <Route path="models" element={<LazyPages.Models />} />
                <Route path="keys" element={<LazyPages.Keys />} />
                <Route path="requests" element={<LazyPages.RequestExplorer />} />
                <Route path="analytics" element={<LazyPages.Analytics />} />
                <Route path="reliability" element={<LazyPages.Reliability />} />
                <Route path="settings" element={<LazyPages.Settings />} />
                <Route path="docs" element={<LazyPages.Docs />} />
              </Route>
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
            <VercelAnalytics />
            <SpeedInsights />
          </BrowserRouter>
        </ToastProvider>
      </AuthProvider>
    </GoogleOAuthProvider>
  );
};

export default App;
