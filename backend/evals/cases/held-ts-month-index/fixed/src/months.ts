/** Return the first moment of a month such as "2026-03", in UTC. */
export function monthStart(month: string): Date {
  const [year, number] = month.split("-").map(Number);
  return new Date(Date.UTC(year, number - 1, 1));
}
