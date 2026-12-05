// "subjective.presenting_concern.rash_history" -> "Rash history"
export function fieldLabel(fieldId: string): string {
  const words = fieldId.slice(fieldId.lastIndexOf(".") + 1).replaceAll("_", " ").replace(/\bdob\b/, "date of birth");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export const day = (iso?: string | null) => iso?.slice(0, 10) ?? "undated";

const month = (iso?: string | null) =>
  iso ? new Date(iso).toLocaleDateString("en-US", { month: "short", year: "numeric" }) : null;

// "Jul 2026 – Nov 2026", or one month when both fall in it
export function span(from?: string | null, to?: string | null): string {
  const [a, b] = [month(from), month(to)];
  return a && b && a !== b ? `${a} – ${b}` : (a ?? b ?? "Undated");
}
