/**
 * A patch, shown as text. Nothing in it is interpreted: it was written by a
 * model. Added and removed lines keep their `+` and `-`, so they are told
 * apart by the mark as well as by colour.
 */

type LineKind = "added" | "removed" | "hunk" | "meta" | "context";

export type DiffFile = { path: string; lines: { kind: LineKind; text: string }[] };

function kindOf(line: string, inHunk: boolean): LineKind {
  if (line.startsWith("@@")) return "hunk";
  if (!inHunk) return "meta";
  if (line.startsWith("+")) return "added";
  if (line.startsWith("-")) return "removed";
  if (line.startsWith("\\")) return "meta";
  return "context";
}

/** The path a file section of a patch is about. */
function pathOf(header: string[]): string {
  const added = header.find((line) => line.startsWith("+++ "))?.slice(4).trim();
  const removed = header.find((line) => line.startsWith("--- "))?.slice(4).trim();
  const strip = (path: string) => path.replace(/^[ab]\//, "");
  if (added && added !== "/dev/null") return strip(added);
  if (removed && removed !== "/dev/null") return strip(removed);
  const git = /^diff --git a\/(.+) b\/(.+)$/.exec(header[0] ?? "");
  return git ? git[2] : "";
}

/**
 * A patch split into one section per file.
 *
 * Git's patches start each file with a `diff --git` line. A patch without
 * them starts a file at a `---` line followed by a `+++` line; inside a hunk
 * that pair could also be a removed and an added line, so it is only taken as
 * a new file when the patch has no `diff --git` lines at all.
 */
export function parseDiff(patch: string): DiffFile[] {
  const lines = patch.replace(/\n$/, "").split("\n");
  const hasGitHeaders = lines.some((line) => line.startsWith("diff --git "));
  const files: DiffFile[] = [];
  let header: string[] = [];
  let current: DiffFile | null = null;
  let inHunk = false;

  lines.forEach((line, index) => {
    const startsFile = hasGitHeaders
      ? line.startsWith("diff --git ")
      : line.startsWith("--- ") &&
        (lines[index + 1] ?? "").startsWith("+++ ") &&
        (inHunk || current === null);
    if (startsFile || current === null) {
      current = { path: "", lines: [] };
      files.push(current);
      header = [];
      inHunk = false;
    }
    if (line.startsWith("@@")) inHunk = true;
    if (!inHunk) {
      header.push(line);
      current.path = pathOf(header);
    }
    current.lines.push({ kind: kindOf(line, inHunk), text: line });
  });
  return files;
}

const LINE_STYLES: Record<LineKind, string> = {
  added: "bg-success-soft text-ink",
  removed: "bg-danger-soft text-ink",
  hunk: "bg-subtle text-muted",
  meta: "text-muted",
  context: "text-body",
};

export function DiffView({ patch, label }: { patch: string; label: string }) {
  const files = parseDiff(patch);
  return (
    <div className="flex flex-col gap-3">
      {files.map((file, index) => (
        <figure key={`${file.path}-${index}`} className="m-0">
          <figcaption className="rounded-t-control border border-b-0 border-line bg-subtle px-3 py-1.5 font-mono text-xs text-ink break-all">
            {file.path || label}
          </figcaption>
          <pre
            aria-label={`${label}: ${file.path || "patch"}`}
            className="m-0 max-h-[32rem] overflow-auto rounded-b-control border border-line bg-surface py-1 font-mono text-xs"
          >
            {file.lines.map((line, number) => (
              <span key={number} className={`block px-3 ${LINE_STYLES[line.kind]}`}>
                {line.text || " "}
              </span>
            ))}
          </pre>
        </figure>
      ))}
    </div>
  );
}

/** A file's content, as text in a box with its path above it. */
export function CodeFile({ path, content }: { path: string; content: string }) {
  return (
    <figure className="m-0">
      <figcaption className="rounded-t-control border border-b-0 border-line bg-subtle px-3 py-1.5 font-mono text-xs text-ink break-all">
        {path}
      </figcaption>
      <pre className="m-0 max-h-[32rem] overflow-auto rounded-b-control border border-line bg-surface p-3 font-mono text-xs">
        {content}
      </pre>
    </figure>
  );
}
