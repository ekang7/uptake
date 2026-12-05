import { PatientFlow } from "@/components/PatientFlow";

export default function Home() {
  return (
    <main className="mx-auto max-w-2xl space-y-6 p-8">
      <h1 className="text-2xl font-semibold">Uptake</h1>
      <PatientFlow />
    </main>
  );
}
