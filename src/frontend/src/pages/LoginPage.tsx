import { useState } from 'react';

import logoDataUrl from '../assets/logo-256.webp?inline';
import { LoginForm } from '../components/LoginForm';
import type { LoginCredentials } from '../types';

interface LoginPageProps {
  onLogin: (credentials: LoginCredentials) => void;
  error: string | null;
  isLoading: boolean;
  authMode?: string;
  oidcButtonLabel?: string | null;
  hideLocalAuth?: boolean;
  oidcAutoRedirect?: boolean;
}

export const LoginPage = ({
  onLogin,
  error,
  isLoading,
  authMode,
  oidcButtonLabel,
  hideLocalAuth,
  oidcAutoRedirect,
}: LoginPageProps) => {
  const logoUrl = logoDataUrl;
  // Navigating away cancels a logo that is still loading, and Firefox then shows
  // it as a broken image until the OIDC provider answers. Hold the auto-redirect
  // until the logo has loaded or failed; a failure must not block sign-in.
  const [logoSettled, setLogoSettled] = useState(false);

  return (
    <div
      className="flex min-h-screen items-center justify-center px-4 py-8"
      style={{ backgroundColor: 'var(--background-color)', color: 'var(--text-color)' }}
    >
      <div className="w-full max-w-md">
        <div
          className="rounded-lg border p-6 shadow-2xl"
          style={{
            backgroundColor: 'var(--card-background)',
            borderColor: 'var(--border-color)',
            color: 'var(--text-color)',
          }}
        >
          <div className="mb-5 text-center">
            <img
              src={logoUrl}
              alt="Logo"
              width={48}
              height={48}
              className="mx-auto h-12 w-12"
              onLoad={() => setLogoSettled(true)}
              onError={() => setLogoSettled(true)}
            />
          </div>
          <LoginForm
            onSubmit={onLogin}
            error={error}
            isLoading={isLoading}
            authMode={authMode}
            oidcButtonLabel={oidcButtonLabel}
            hideLocalAuth={hideLocalAuth}
            oidcAutoRedirect={oidcAutoRedirect && logoSettled}
          />
        </div>
      </div>
    </div>
  );
};
