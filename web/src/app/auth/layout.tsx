import AuthPageGuard from "@/components/auth/AuthPageGuard";

export interface LayoutProps {
  children: React.ReactNode;
}

// The server renders the auth pages (`fetchAuthPageFallbackSS`), so each form
// below /auth must be inside the guard.
export default function Layout({ children }: LayoutProps) {
  return <AuthPageGuard>{children}</AuthPageGuard>;
}
