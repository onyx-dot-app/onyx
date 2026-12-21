import { LibraryShell } from "@/sections/library/LibraryShell";

export interface LayoutProps {
  children: React.ReactNode;
}

export default function Layout({ children }: LayoutProps) {
  return <LibraryShell>{children}</LibraryShell>;
}
