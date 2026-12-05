import { ProviderPage } from "@/components/ProviderPage";

export default async function Page({ params }: PageProps<"/provider/[id]">) {
  const { id } = await params;
  return (
    <main className="mx-auto max-w-3xl space-y-6 p-8">
      <ProviderPage key={id} id={id} />
    </main>
  );
}
