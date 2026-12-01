import { ActivityLevel, HealthProfile, ProductCategory, UserPreferences } from '../types';

export const PRODUCT_CATEGORIES: ProductCategory[] = [
  'Breakfast & Cereal',
  'Spreads & Condiments',
  'Snacks & Bars',
  'Beverages',
  'Dairy & Alternatives',
  'Pantry Staples',
];

export const ACTIVITY_LEVELS: ActivityLevel[] = [
  'Sedentary',
  'Lightly Active',
  'Moderately Active',
  'Very Active',
];

export const MEDICAL_CONDITION_OPTIONS = [
  'Diabetes',
  'High blood pressure',
  'Heart conditions',
  'Kidney conditions',
] as const;

export const ALLERGY_OPTIONS = [
  'Peanuts',
  'Milk',
  'Soy',
  'Gluten',
  'Eggs',
  'Tree nuts',
  'Shellfish',
] as const;

export const DIETARY_PREFERENCE_OPTIONS = [
  'Vegetarian',
  'Vegan',
  'Gluten-free',
  'Dairy-free',
  'Low sugar',
  'Low sodium',
] as const;

export const HEALTH_GOAL_OPTIONS = [
  'General healthy eating',
  'Weight management',
  'Muscle building',
  'Sugar reduction',
  'Heart health',
  'Balanced nutrition',
] as const;

export function createEmptyHealthProfile(fullName = ''): HealthProfile {
  return {
    personal: {
      fullName,
      age: '',
      gender: '',
      heightCm: '',
      weightKg: '',
      activityLevel: 'Moderately Active',
    },
    medicalConditions: [],
    customMedicalConditions: [],
    allergies: [],
    customAllergies: [],
    dietaryPreferences: [],
    healthGoals: [],
    updatedAt: new Date().toISOString(),
  };
}

export const DEFAULT_USER_PREFERENCES: UserPreferences = {
  notifications: {
    allergenAlerts: true,
    weeklySummary: true,
    productUpdates: false,
    comparisonTips: true,
  },
  privacy: {
    applyProfileByDefault: true,
    saveScanImagesLocally: true,
    anonymizedTelemetryOptIn: false,
  },
};
