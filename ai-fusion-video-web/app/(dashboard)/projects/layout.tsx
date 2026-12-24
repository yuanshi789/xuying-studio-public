import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "项目片单",
};

export default function ProjectsLayout({ children }: { children: React.ReactNode }) {
  return <>{children}</>;
}
