import { useCallback, useEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from "react";

import { api } from "../api";
import type { Me } from "../api/types";
import { AuthContext, type AuthState } from "./context";
import { getToken, onTokenChange, setToken } from "./token";

export function AuthProvider({ children }: { children: ReactNode }) {
  const token = useSyncExternalStore(onTokenChange, getToken);
  const [me, setMe] = useState<Me | null>(null);
  const [loadedFor, setLoadedFor] = useState<string | null>(null);

  useEffect(() => {
    if (!token) return;
    let cancelled = false;
    // Roles shown in the UI come from /auth/me (server-side, from PostgreSQL), never from the JWT.
    api
      .me()
      .then((m) => {
        if (!cancelled) setMe(m);
      })
      .catch(() => {
        if (!cancelled) setToken(null);
      })
      .finally(() => {
        if (!cancelled) setLoadedFor(token);
      });
    return () => {
      cancelled = true;
    };
  }, [token]);

  const login = useCallback(async (email: string, password: string) => {
    const res = await api.login(email, password);
    setToken(res.access_token);
  }, []);

  const logout = useCallback(() => {
    setToken(null);
    setMe(null);
  }, []);

  const value = useMemo<AuthState>(
    () => ({
      me: token ? me : null,
      loading: token !== null && loadedFor !== token,
      login,
      logout,
    }),
    [token, me, loadedFor, login, logout],
  );

  return <AuthContext value={value}>{children}</AuthContext>;
}
