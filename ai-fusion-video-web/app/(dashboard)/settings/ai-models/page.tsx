import { redirect } from "next/navigation";

export default function LegacySettingsPage() {
  redirect("/admin/ai-models");
}
