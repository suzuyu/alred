/** Presentation of a bounded, already authorized unified diff. No diff calculation. */
export type ConfigDiffRow = {
  kind: "context" | "change" | "note";
  left?: string;
  right?: string;
  leftLine?: number;
  rightLine?: number;
  note?: string;
};

export function configDiffRows(diff: string): ConfigDiffRow[] | null {
  if (!diff) return [];
  const lines = diff.split("\n");
  if (lines.at(-1) === "") lines.pop();
  const rows: ConfigDiffRow[] = [];
  let oldLine = 0,
    newLine = 0,
    oldRemaining = 0,
    newRemaining = 0;
  let active = false;
  let removed: { text: string; line: number }[] = [];
  let added: { text: string; line: number }[] = [];
  function flush() {
    for (let i = 0; i < Math.max(removed.length, added.length); i++) {
      rows.push({
        kind: "change",
        left: removed[i]?.text,
        leftLine: removed[i]?.line,
        right: added[i]?.text,
        rightLine: added[i]?.line,
      });
    }
    removed = [];
    added = [];
  }
  for (const line of lines) {
    const hunk = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@.*$/.exec(line);
    if (hunk) {
      if (oldRemaining || newRemaining) return null;
      flush();
      [oldLine, oldRemaining, newLine, newRemaining] = [
        Number(hunk[1]),
        Number(hunk[2] ?? 1),
        Number(hunk[3]),
        Number(hunk[4] ?? 1),
      ];
      if (
        ![oldLine, oldRemaining, newLine, newRemaining].every(
          Number.isSafeInteger,
        )
      )
        return null;
      active = true;
      rows.push({ kind: "note", note: line });
    } else if (!active) {
      if (
        !/^(diff --git |index |--- |\+\+\+ |old mode |new mode |new file mode |deleted file mode )/.test(
          line,
        )
      )
        return null;
    } else if (line === "\\ No newline at end of file") {
      flush();
      rows.push({ kind: "note", note: "直前の行には末尾の改行がありません。" });
    } else if (line.startsWith(" ") && oldRemaining > 0 && newRemaining > 0) {
      flush();
      rows.push({
        kind: "context",
        left: line.slice(1),
        right: line.slice(1),
        leftLine: oldLine++,
        rightLine: newLine++,
      });
      oldRemaining--;
      newRemaining--;
    } else if (line.startsWith("-") && oldRemaining > 0) {
      // A deletion following an insertion starts a distinct edit block.
      if (added.length) flush();
      removed.push({ text: line.slice(1), line: oldLine++ });
      oldRemaining--;
    } else if (line.startsWith("+") && newRemaining > 0) {
      added.push({ text: line.slice(1), line: newLine++ });
      newRemaining--;
    } else return null;
  }
  if (!active || oldRemaining || newRemaining) return null;
  flush();
  return rows;
}
