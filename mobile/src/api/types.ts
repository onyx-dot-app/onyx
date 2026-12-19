export interface UserPreferences {
  pinned_assistants?: number[] | null;
}

export interface CurrentUser {
  id: string;
  email: string;
  is_active: boolean;
  is_anonymous_user?: boolean | null;
  // `/me` always returns preferences; keep it required to surface a boundary mismatch rather
  // than silently treating malformed data as "no pinned assistants".
  preferences: UserPreferences;
}
