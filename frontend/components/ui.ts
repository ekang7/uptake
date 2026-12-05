export const button =
  "rounded-md bg-blue-700 px-4 py-2 font-medium text-white disabled:cursor-not-allowed disabled:opacity-40";
export const input = "w-full rounded-md border border-gray-400 bg-transparent p-2";
export const chip = (on: boolean) =>
  `rounded-full border px-3 py-1 text-sm ${on ? "border-blue-700 bg-blue-700 text-white" : "border-gray-400"}`;
