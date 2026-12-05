"use client";
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { TimelineRow } from "@/lib/types";

const COLORS = ["#2563eb", "#dc2626", "#059669", "#d97706", "#7c3aed"];

export function Timeline({ rows }: { rows: TimelineRow[] }) {
  const plotted = rows.filter((r) => r.date && r.severity != null);
  const symptoms = [...new Set(plotted.map((r) => r.symptom))];
  // One point per reading, so same-day scores are all drawn.
  const data = [...plotted]
    .sort((a, b) => a.date!.localeCompare(b.date!))
    .map((r) => ({ date: r.date, [r.symptom]: r.severity }));
  if (!rows.length) return <p>No timeline entries.</p>;

  return (
    <div className="space-y-4">
      {data.length > 0 && (
        <div className="h-64" role="img" aria-label="Symptom severity over time; values are in the table below">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={data}>
              <CartesianGrid strokeDasharray="3 3" />
              <XAxis dataKey="date" />
              <YAxis domain={[0, 10]} />
              <Tooltip />
              <Legend />
              {symptoms.map((s, i) => (
                // A function key, so a symptom name containing "." is not read as a path.
                <Line key={s} name={s} dataKey={(d: Record<string, unknown>) => d[s]} stroke={COLORS[i % COLORS.length]} connectNulls />
              ))}
            </LineChart>
          </ResponsiveContainer>
        </div>
      )}
      <table className="w-full text-left text-sm">
        <thead>
          <tr>{["Date", "Symptom", "Attribute", "Value", "Severity", "Source"].map((h) => <th key={h}>{h}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-t border-gray-300">
              <td>{r.date ?? "undated"}</td>
              <td>{r.symptom}</td>
              <td>{r.attribute}</td>
              <td>{r.value}</td>
              <td>{r.severity ?? "—"}</td>
              <td><a className="underline" href={`#m-${r.message_id}`}>message</a></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
