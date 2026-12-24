import { redirect } from "next/navigation";

export default function GeneralSettingsRedirect() {
  redirect("/admin/system");
}
