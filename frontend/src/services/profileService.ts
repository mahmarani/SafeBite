import { HealthProfile, UserPreferences } from '../types';
import { apiRequest, authHeaders } from './authService';

/**
 * Health and medical information is sensitive.
 * This service persists profile and preferences per authenticated user in MongoDB
 * and intentionally avoids logging profile contents to the browser console.
 */
export const profileService = {
  async saveHealthProfile(profile: HealthProfile): Promise<HealthProfile> {
    return apiRequest<HealthProfile>('/me/profile', {
      method: 'PUT',
      headers: authHeaders(),
      body: JSON.stringify(profile),
    });
  },

  async resetHealthProfile(): Promise<HealthProfile> {
    return apiRequest<HealthProfile>('/me/profile/reset', {
      method: 'POST',
      headers: authHeaders(),
    });
  },

  async savePreferences(preferences: UserPreferences): Promise<UserPreferences> {
    return apiRequest<UserPreferences>('/me/preferences', {
      method: 'PUT',
      headers: authHeaders(),
      body: JSON.stringify(preferences),
    });
  },
};
