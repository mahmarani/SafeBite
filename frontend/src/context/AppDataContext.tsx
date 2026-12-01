import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import type { UploadedImageAsset } from '../components/scanner/ImageDropzone';
import { createEmptyHealthProfile, DEFAULT_USER_PREFERENCES } from '../data/defaultProfile';
import { INITIAL_MOCK_PRODUCTS } from '../data/mockProducts';
import { analysisService } from '../services/analysisService';
import { profileService } from '../services/profileService';
import { workspaceService } from '../services/workspaceService';
import {
  HealthProfile,
  ProductAnalysis,
  ProductScanInput,
  UserPreferences,
} from '../types';
import { useAuth } from './AuthContext';

interface DashboardStats {
  totalScanned: number;
  healthyCount: number;
  moderateCount: number;
  requiresAttentionCount: number;
  averageScore: number;
  savedCount: number;
}

interface AppDataContextValue {
  analyses: ProductAnalysis[];
  savedIds: string[];
  compareIds: [string, string];
  healthProfile: HealthProfile;
  preferences: UserPreferences;
  isDataLoading: boolean;
  stats: DashboardStats;
  getAnalysisById: (id: string) => ProductAnalysis | undefined;
  addScannedAnalysis: (
    asset: UploadedImageAsset,
    input: ProductScanInput,
    onStageChange?: (stepIndex: number) => void
  ) => Promise<ProductAnalysis>;
  deleteAnalysis: (id: string) => Promise<void>;
  clearAllAnalyses: () => Promise<void>;
  restoreSampleAnalyses: () => Promise<void>;
  toggleSavedAnalysis: (id: string) => Promise<boolean>;
  isSavedAnalysis: (id: string) => boolean;
  setCompareSelection: (ids: [string, string]) => void;
  addProductToCompare: (id: string) => void;
  updateHealthProfile: (next: HealthProfile) => Promise<HealthProfile>;
  resetHealthProfile: () => Promise<HealthProfile>;
  updatePreferences: (next: UserPreferences) => Promise<void>;
}

const AppDataContext = createContext<AppDataContextValue | null>(null);

export function AppDataProvider({ children }: { children: React.ReactNode }) {
  const { user } = useAuth();

  const [analyses, setAnalyses] = useState<ProductAnalysis[]>([]);
  const [savedIds, setSavedIds] = useState<string[]>([]);
  const [compareIds, setCompareIds] = useState<[string, string]>(['', '']);
  const [healthProfile, setHealthProfile] = useState<HealthProfile>(() =>
    createEmptyHealthProfile(user?.fullName || '')
  );
  const [preferences, setPreferences] = useState<UserPreferences>(DEFAULT_USER_PREFERENCES);
  const [isDataLoading, setIsDataLoading] = useState(false);

  // Load strictly the authenticated user's profile, preferences, and scan history from MongoDB.
  useEffect(() => {
    if (!user) {
      setAnalyses([]);
      setSavedIds([]);
      setCompareIds(['', '']);
      setHealthProfile(createEmptyHealthProfile(''));
      setPreferences(DEFAULT_USER_PREFERENCES);
      setIsDataLoading(false);
      return;
    }

    let cancelled = false;
    setAnalyses([]);
    setSavedIds([]);
    setCompareIds(['', '']);
    setHealthProfile(createEmptyHealthProfile(user.fullName));
    setPreferences(DEFAULT_USER_PREFERENCES);
    setIsDataLoading(true);

    workspaceService
      .getWorkspace()
      .then((workspace) => {
        if (cancelled) return;
        setHealthProfile(workspace.healthProfile);
        setPreferences(workspace.preferences);
        setAnalyses(workspace.analyses);
        setSavedIds(workspace.savedIds);
        setCompareIds(workspace.compareIds);
      })
      .catch(() => {
        // Keep clean empty user state if backend workspace fetch fails transiently.
      })
      .finally(() => {
        if (!cancelled) setIsDataLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [user?.id]);

  const stats = useMemo<DashboardStats>(() => {
    const totalScanned = analyses.length;
    const healthyCount = analyses.filter((a) => a.healthStatus === 'Healthy').length;
    const moderateCount = analyses.filter((a) => a.healthStatus === 'Moderate').length;
    const requiresAttentionCount = analyses.filter(
      (a) => a.healthStatus === 'Requires attention'
    ).length;
    const scored = analyses.filter((item) => item.healthScore !== null);
    const averageScore =
      scored.length > 0
        ? Math.round(
            scored.reduce((sum, item) => sum + (item.healthScore ?? 0), 0) / scored.length
          )
        : 0;
    const validSaved = savedIds.filter((id) => analyses.some((a) => a.id === id)).length;

    return {
      totalScanned,
      healthyCount,
      moderateCount,
      requiresAttentionCount,
      averageScore,
      savedCount: validSaved,
    };
  }, [analyses, savedIds]);

  const getAnalysisById = useCallback(
    (id: string) => analyses.find((item) => item.id === id),
    [analyses]
  );

  const addScannedAnalysis = useCallback(
    async (
      asset: UploadedImageAsset,
      input: ProductScanInput,
      onStageChange?: (stepIndex: number) => void
    ) => {
      const result = await analysisService.analyzeProduct(asset, input, {
        onStageChange,
      });
      setAnalyses((prev) => [result, ...prev]);
      return result;
    },
    []
  );

  const deleteAnalysis = useCallback(async (id: string) => {
    await analysisService.deleteAnalysis(id);
    setAnalyses((prev) => prev.filter((item) => item.id !== id));
    setSavedIds((prev) => prev.filter((savedId) => savedId !== id));
  }, []);

  const clearAllAnalyses = useCallback(async () => {
    await analysisService.clearAllAnalyses();
    setAnalyses([]);
    setSavedIds([]);
    setCompareIds(['', '']);
  }, []);

  const restoreSampleAnalyses = useCallback(async () => {
    const demoSeed = INITIAL_MOCK_PRODUCTS.map((item) => ({ ...item, isDemo: true }));
    const defaultSaved = ['prod-whole-grain-cereal', 'prod-greek-yogurt'];
    const workspace = await analysisService.restoreSampleAnalyses(demoSeed, defaultSaved);
    setAnalyses(workspace.analyses);
    setSavedIds(workspace.savedIds);
  }, []);

  const toggleSavedAnalysis = useCallback(
    async (id: string) => {
      const nextSaved = !savedIds.includes(id);
      await analysisService.setBookmark(id, nextSaved);
      setSavedIds((prev) =>
        nextSaved ? (prev.includes(id) ? prev : [...prev, id]) : prev.filter((item) => item !== id)
      );
      return nextSaved;
    },
    [savedIds]
  );

  const isSavedAnalysis = useCallback(
    (id: string) => savedIds.includes(id),
    [savedIds]
  );

  const setCompareSelection = useCallback((ids: [string, string]) => {
    setCompareIds(ids);
    void analysisService.saveCompareIds(ids).catch(() => {});
  }, []);

  const addProductToCompare = useCallback(
    (id: string) => {
      setCompareIds((prev) => {
        const [first] = prev;
        if (first === id || prev[1] === id) return prev;
        const fallbackSecond =
          analyses.find((a) => a.id !== id && a.id === first)?.id ||
          analyses.find((a) => a.id !== id)?.id ||
          '';
        const next: [string, string] = [id, fallbackSecond];
        void analysisService.saveCompareIds(next).catch(() => {});
        return next;
      });
    },
    [analyses]
  );

  const updateHealthProfile = useCallback(async (next: HealthProfile) => {
    const saved = await profileService.saveHealthProfile(next);
    setHealthProfile(saved);
    return saved;
  }, []);

  const resetHealthProfile = useCallback(async () => {
    const fresh = await profileService.resetHealthProfile();
    setHealthProfile(fresh);
    return fresh;
  }, []);

  const updatePreferences = useCallback(async (next: UserPreferences) => {
    const saved = await profileService.savePreferences(next);
    setPreferences(saved);
  }, []);

  return (
    <AppDataContext.Provider
      value={{
        analyses,
        savedIds,
        compareIds,
        healthProfile,
        preferences,
        isDataLoading,
        stats,
        getAnalysisById,
        addScannedAnalysis,
        deleteAnalysis,
        clearAllAnalyses,
        restoreSampleAnalyses,
        toggleSavedAnalysis,
        isSavedAnalysis,
        setCompareSelection,
        addProductToCompare,
        updateHealthProfile,
        resetHealthProfile,
        updatePreferences,
      }}
    >
      {children}
    </AppDataContext.Provider>
  );
}

export function useAppData() {
  const ctx = useContext(AppDataContext);
  if (!ctx) throw new Error('useAppData must be used within AppDataProvider');
  return ctx;
}
