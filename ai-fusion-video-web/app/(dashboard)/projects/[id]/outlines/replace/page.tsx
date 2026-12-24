import { redirect } from "next/navigation";

export default async function ReplaceOutlinePage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  redirect(`/projects?project=${encodeURIComponent(id)}`);
}
