// "subjective.presenting_concern.rash_history" -> "Rash history"
export function fieldLabel(fieldId: string): string {
  const words = fieldId.slice(fieldId.lastIndexOf(".") + 1).replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export const day = (iso?: string | null) => iso?.slice(0, 10) ?? "undated";
