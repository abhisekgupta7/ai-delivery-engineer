const lineStyles: Record<string, string> = {
  "+": "bg-added text-added-text",
  "-": "bg-removed text-accent-text",
  "@": "text-muted",
};

/** A unified diff. Added and removed lines keep their + and - signs. */
export function Diff({ path, patch }: { path?: string; patch: string }) {
  const lines = patch
    .split("\n")
    .filter((line) => !line.startsWith("--- ") && !line.startsWith("+++ "));
  return (
    <figure className="min-w-0 border border-rule bg-white">
      {path && (
        <figcaption className="border-b border-rule px-4 py-2 font-mono text-xs text-muted">
          {path}
        </figcaption>
      )}
      <pre
        tabIndex={0}
        aria-label={path ? `Changes to ${path}` : "Changes"}
        className="overflow-x-auto py-2 font-mono text-[0.8rem] leading-6"
      >
        <code className="block w-max min-w-full">
          {lines.map((line, index) => (
            <span
              key={index}
              className={`block px-4 ${lineStyles[line[0]] ?? ""}`}
            >
              {line || " "}
            </span>
          ))}
        </code>
      </pre>
    </figure>
  );
}
