import type { MinimalUserSnapshot } from "@onyx-ai/shared/api";

export interface CustomRefreshTokenResponse {
  access_token: string;
  refresh_token: string;
  session: {
    exp: number;
  };
  userinfo: {
    sub: string;
    familyName: string;
    givenName: string;
    fullName: string;
    userId: string;
    email: string;
  };
}

/**
 * How a user shows to other users: the fields of an avatar and a display
 * name. Only the email is certain: a deleted account leaves nothing else.
 */
export interface UserIdentity
  extends
    Pick<MinimalUserSnapshot, "email">,
    Partial<
      Pick<
        MinimalUserSnapshot,
        "personal_name" | "preferred_name" | "profile_image_file_id"
      >
    > {
  id?: string | null;
}
