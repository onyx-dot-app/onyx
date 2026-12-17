export interface UserPreferences {
  pinned_assistants?: number[] | null;
}

export interface CurrentUser {
  id: string;
  email: string;
  is_active: boolean;
  // `/me` always returns preferences; keep it required to surface a boundary mismatch rather
  // than silently treating malformed data as "no pinned assistants".
  preferences: UserPreferences;
}
