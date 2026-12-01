import { UserAccount } from '../types';
import { STORAGE_KEYS, storageService } from './storageService';

export const API_BASE_URL = (
  (import.meta.env.VITE_API_BASE_URL as string | undefined) || 'http://127.0.0.1:8000'
).replace(/\/$/, '');

export function resolveMediaUrl(url?: string | null): string | null {
  if (!url) return null;
  if (url.startsWith('/media/')) {
    return `${API_BASE_URL}${url}`;
  }
  return url;
}

interface AuthSession {
  token: string;
  user: UserAccount;
}
interface ApiUser {
  id: string;
  full_name: string;
  email: string;
  created_at: string;
}
interface AuthApiResponse {
  access_token: string;
  user: ApiUser;
}

function toUserAccount(user: ApiUser): UserAccount {
  return { id: user.id, fullName: user.full_name, email: user.email, createdAt: user.created_at };
}

function getSession(): AuthSession | null {
  return storageService.get<AuthSession | null>(STORAGE_KEYS.SESSION, null);
}

export function authHeaders(): Record<string, string> {
  const session = getSession();
  return session ? { Authorization: `Bearer ${session.token}` } : {};
}

export async function apiRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...options,
      headers: {
        'Content-Type': 'application/json',
        ...options.headers,
      },
    });
  } catch {
    throw new Error('Cannot reach the server. Make sure the SafeBite API is running.');
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail || 'Something went wrong. Please try again.');
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

function storeSession(response: AuthApiResponse): UserAccount {
  const user = toUserAccount(response.user);
  storageService.set(STORAGE_KEYS.SESSION, { token: response.access_token, user });
  return user;
}

export const authService = {
  getCurrentUser(): UserAccount | null {
    return getSession()?.user || null;
  },
  async restoreSession(): Promise<UserAccount | null> {
    const session = getSession();
    if (!session) return null;
    try {
      const apiUser = await apiRequest<ApiUser>('/auth/me', { headers: authHeaders() });
      const user = toUserAccount(apiUser);
      storageService.set(STORAGE_KEYS.SESSION, { ...session, user });
      return user;
    } catch {
      storageService.remove(STORAGE_KEYS.SESSION);
      return null;
    }
  },
  async login(email: string, password: string): Promise<UserAccount> {
    return storeSession(
      await apiRequest<AuthApiResponse>('/auth/login', {
        method: 'POST',
        body: JSON.stringify({ email, password }),
      })
    );
  },
  async register(payload: { fullName: string; email: string; password: string }): Promise<UserAccount> {
    return storeSession(
      await apiRequest<AuthApiResponse>('/auth/register', {
        method: 'POST',
        body: JSON.stringify({
          full_name: payload.fullName,
          email: payload.email,
          password: payload.password,
        }),
      })
    );
  },
  async updateAccount(updates: { fullName: string; email: string }): Promise<UserAccount> {
    const apiUser = await apiRequest<ApiUser>('/auth/me', {
      method: 'PUT',
      headers: authHeaders(),
      body: JSON.stringify({ full_name: updates.fullName, email: updates.email }),
    });
    const session = getSession();
    const user = toUserAccount(apiUser);
    if (session) storageService.set(STORAGE_KEYS.SESSION, { ...session, user });
    return user;
  },
  async changePassword(currentPassword: string, newPassword: string): Promise<void> {
    await apiRequest<void>('/auth/me/password', {
      method: 'PUT',
      headers: authHeaders(),
      body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
    });
  },
  async deleteAccount(): Promise<void> {
    await apiRequest<void>('/auth/me', { method: 'DELETE', headers: authHeaders() });
    storageService.clearAllAppData();
  },
  logout(): void {
    storageService.clearAllAppData();
  },
};
