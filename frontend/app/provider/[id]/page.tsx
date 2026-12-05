import { ProviderView } from "@/components/ProviderView";
import { getProviderView } from "@/lib/api";

export default async function Page({ params }: PageProps<"/provider/[id]">) {
  const view = await getProviderView((await params).id);
  return (
    <main className="mx-auto max-w-3xl space-y-6 p-8">
      <h1 className="text-2xl font-semibold">Pre-visit summary · session {view.session_id}</h1>
      <ProviderView view={view} />
    </main>
  );
}
