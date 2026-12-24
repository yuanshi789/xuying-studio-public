import type { Metadata } from "next";
import { MainContentFrame } from "@/components/dashboard/main-content-frame";
import { AdminGate } from "./_components/admin-gate";

export const metadata: Metadata = {
  title: "管理端",
};

export default function AdminLayout({ children }: { children: React.ReactNode }) {
  return (
    <MainContentFrame width="settings">
      <AdminGate>{children}</AdminGate>
    </MainContentFrame>
  );
}
