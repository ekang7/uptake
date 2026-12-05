"use client";
import { useEffect, useState } from "react";
import { getProviderView } from "@/lib/api";
import type { ProviderSessionView } from "@/lib/types";
import { ProviderView } from "./ProviderView";

// Fetched in the browser: the frontend container cannot reach the API at its browser-facing address.
export function ProviderPage({ id }: { id: string }) {
  const [view, setView] = useState<ProviderSessionView>();
  const [error, setError] = useState("");
  useEffect(() => {
    getProviderView(id).then(setView, (e: Error) => setError(e.message));
  }, [id]);

  if (error) return <p role="alert" className="text-red-700">{error}</p>;
  if (!view) return <p role="status">Loading…</p>;
  return (
    <>
      <h1 className="text-2xl font-semibold">Pre-visit summary · session {view.session_id}</h1>
      <ProviderView view={view} />
    </>
  );
}
