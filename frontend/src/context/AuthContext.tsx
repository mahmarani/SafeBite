import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { authService } from '../services/authService';
import { UserAccount } from '../types';

type Result = { ok: boolean; error?: string };

interface AuthContextValue {
  user: UserAccount | null;
  isAuthenticated: boolean;
  isLoading: boolean;
  login: (email: string, password: string) => Promise<Result>;
  register: (payload: { fullName: string; email: string; password: string }) => Promise<Result>;
  updateAccount: (updates: { fullName: string; email: string }) => Promise<Result>;
  changePassword: (currentPassword: string, newPassword: string) => Promise<Result>;
  logout: () => void;
  deleteAccount: () => Promise<Result>;
}

const AuthContext = createContext<AuthContextValue | null>(null);
const errorMessage = (error: unknown, fallback: string) => error instanceof Error ? error.message : fallback;

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<UserAccount | null>(() => authService.getCurrentUser());
  const [isLoading, setIsLoading] = useState(true);

  useEffect(() => {
    authService.restoreSession().then(setUser).finally(() => setIsLoading(false));
  }, []);

  const login = useCallback(async (email: string, password: string): Promise<Result> => {
    try {
      setUser(await authService.login(email, password));
      return { ok: true };
    } catch (error) {
      return { ok: false, error: errorMessage(error, 'Unable to sign in.') };
    }
  }, []);

  const register = useCallback(async (payload: { fullName: string; email: string; password: string }): Promise<Result> => {
    try {
      setUser(await authService.register(payload));
      return { ok: true };
    } catch (error) {
      return { ok: false, error: errorMessage(error, 'Could not create account.') };
    }
  }, []);

  const updateAccount = useCallback(async (updates: { fullName: string; email: string }): Promise<Result> => {
    if (!user) return { ok: false, error: 'Not authenticated.' };
    try {
      setUser(await authService.updateAccount(updates));
      return { ok: true };
    } catch (error) {
      return { ok: false, error: errorMessage(error, 'Could not update account.') };
    }
  }, [user]);

  const changePassword = useCallback(async (currentPassword: string, newPassword: string): Promise<Result> => {
    if (!user) return { ok: false, error: 'Not authenticated.' };
    try {
      await authService.changePassword(currentPassword, newPassword);
      return { ok: true };
    } catch (error) {
      return { ok: false, error: errorMessage(error, 'Could not update password.') };
    }
  }, [user]);

  const logout = useCallback(() => {
    authService.logout();
    setUser(null);
  }, []);

  const deleteAccount = useCallback(async (): Promise<Result> => {
    if (!user) return { ok: false, error: 'Not authenticated.' };
    try {
      await authService.deleteAccount();
      setUser(null);
      return { ok: true };
    } catch (error) {
      return { ok: false, error: errorMessage(error, 'Could not delete account.') };
    }
  }, [user]);

  return <AuthContext.Provider value={{ user, isAuthenticated: Boolean(user), isLoading, login, register, updateAccount, changePassword, logout, deleteAccount }}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used within AuthProvider');
  return ctx;
}
