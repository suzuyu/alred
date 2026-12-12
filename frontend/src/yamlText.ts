export function yaml(value: any, depth = 0): string {
  const pad = "  ".repeat(depth);
  if (Array.isArray(value))
    return value.length
      ? value
          .map((v) =>
            typeof v === "object"
              ? `${pad}-\n${yaml(v, depth + 1)}`
              : `${pad}- ${JSON.stringify(v)}\n`,
          )
          .join("")
      : `${pad}[]\n`;
  if (value && typeof value === "object" && !Object.keys(value).length)
    return pad + "{}\n";
  if (value && typeof value === "object")
    return Object.entries(value)
      .map(
        ([k, v]) =>
          `${pad}${JSON.stringify(k)}:${v && typeof v === "object" ? `\n${yaml(v, depth + 1)}` : ` ${JSON.stringify(v)}\n`}`,
      )
      .join("");
  return pad + JSON.stringify(value) + "\n";
}
