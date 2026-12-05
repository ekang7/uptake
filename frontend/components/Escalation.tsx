// Fixed server-sent text; only its bold and bullet markup is rendered. No controls: the intake is over.
const bold = (line: string) => line.split("**").map((part, i) => (i % 2 ? <strong key={i}>{part}</strong> : part));

export function Escalation({ message }: { message?: string | null }) {
  const lines = (message || "This may be an emergency. Call 911 or go to the nearest emergency room. Call or text 988 for a suicide or crisis line.")
    .replace(/<!--[\s\S]*?-->/g, "").split("\n").filter((l) => l.trim());
  return (
    <section role="alert" className="space-y-3 rounded-lg border-4 border-red-700 p-6 text-lg">
      {lines.map((line) =>
        line.startsWith("- ")
          ? <p key={line} className="pl-4">• {bold(line.slice(2))}</p>
          : <p key={line}>{bold(line)}</p>,
      )}
    </section>
  );
}
