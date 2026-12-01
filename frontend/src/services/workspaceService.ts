import { HealthProfile, ProductAnalysis, UserPreferences } from '../types';
import { apiRequest, authHeaders } from './authService';

export interface UserWorkspace {
  healthProfile: HealthProfile;
  preferences: UserPreferences;
  analyses: ProductAnalysis[];
  savedIds: string[];
  compareIds: [string, string];
}

export const workspaceService = {
  async getWorkspace(): Promise<UserWorkspace> {
    return apiRequest<UserWorkspace>('/me/workspace', {
      headers: authHeaders(),
    });
  },
};
