const statusLabels: Record<string, string> = {
  pending: "Waiting to start",
  running: "In progress",
  awaiting_approval: "Fix proposed",
  completed: "Finished",
  partial: "Partly finished",
  failed: "Failed",
  timed_out: "Timed out",
  cancel_requested: "Cancelling",
  cancelled: "Cancelled",
};

export function statusLabel(status: string): string {
  return statusLabels[status] ?? status;
}

export function formatTime(value: string): string {
  const time = new Date(value).toLocaleString("en-GB", {
    dateStyle: "medium",
    timeStyle: "short",
    timeZone: "UTC",
  });
  return `${time} UTC`;
}
