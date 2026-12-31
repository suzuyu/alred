import React, { useState } from "react";
import { format, ipv4, type networkInput, type Usage } from "./LabNetworkInput";

const names = {
  dynamic: "動的",
  fixed: "固定",
  excluded: "除外",
  protected: "保護",
  conflict: "重複",
  reserved: "予約",
  unused: "未指定",
};
const priority: Usage[] = [
  "conflict",
  "protected",
  "excluded",
  "dynamic",
  "fixed",
  "unused",
  "reserved",
];
type Preview = NonNullable<ReturnType<typeof networkInput>["preview"]>;

function addresses(first: number, last: number) {
  return first === last ? format(first) : format(first) + " ～ " + format(last);
}

export function LabNetworkPreview({
  model,
  incomplete,
  reservations,
}: {
  reservations?: { ip: string }[];
  model: Preview;
  incomplete: boolean;
}) {
  const { subnet, spans, counts, conflict, start } = model;
  const leased = new Set(reservations?.map((r) => r.ip));
  const [selected, setSelected] = useState(conflict ?? start);
  const [search, query] = useState("");
  function select(ip: number) {
    query("");
    setSelected(ip);
  }
  const [page, setPage] = useState(0);
  const size = subnet.last - subnet.first + 1;
  const wide = size > 65536;
  const target = ipv4(search.trim());
  const found =
    target !== undefined && target >= subnet.first && target <= subnet.last;
  // A page boundary is for display only. Reserved IPs belong to the original subnet.
  const base = Math.max(subnet.first, selected - (selected % 256));
  const end = Math.min(subnet.last, base + 255);
  const current = Math.max(subnet.first, selected - (selected % 16));
  const detailEnd = Math.min(current + 15, end);
  const cells: Usage[] = [];
  for (const span of spans) {
    if (span.first > end) break;
    for (
      let ip = Math.max(base, span.first);
      ip <= Math.min(span.last, end);
      ip++
    )
      cells.push(span.usage);
  }
  const offset = current - base;
  const entries = wide ? spans.filter((s) => s.usage !== "unused") : [];
  const conflicts = spans.filter((s) => s.usage === "conflict");
  const pageStart = Math.min(
    page,
    Math.floor(Math.max(0, entries.length - 1) / 8) * 8,
  );

  return (
    <section
      className="lab-ip"
      aria-label="割り当て予定"
      onChange={(event) => event.stopPropagation()}
    >
      <div className="lab-ip-line">
        <strong>
          割り当て予定　{format(subnet.first)}/{32 - Math.log2(size)}
        </strong>
        <span>
          動的 {counts.dynamic} 件　固定候補 {counts.fixed} 件　除外{" "}
          {counts.excluded} 件
          {leased.size > 0 &&
            " ／ 同一管理網の固定予約 " + leased.size + " 件（●）"}
        </span>
        {conflict !== undefined && (
          <button
            type="button"
            data-use="conflict"
            onClick={() => select(conflict)}
          >
            重複 {counts.conflict} 件を確認
          </button>
        )}
      </div>
      <small>
        {incomplete && "入力中のため、読み取れる範囲のみ表示します。"}
        「未指定」は今回の設定に含まれない IP です。外部 DHCP
        や他の機器との重複は別途確認してください。
      </small>
      {wide ? (
        <>
          <div className="lab-ip-line">
            <label>
              IPv4 を検索　
              <input
                value={search}
                onChange={(e) => query(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    if (found) setSelected(target);
                  }
                }}
              />
            </label>
            <button
              type="button"
              disabled={!found}
              onClick={() => found && setSelected(target)}
            >
              IP を表示
            </button>
            {search && !found && (
              <small>管理網内の IPv4 を入力してください。</small>
            )}
          </div>
          <details>
            <summary>範囲一覧（未指定を除く）</summary>
            <div className="lab-ip-line">
              {entries.slice(pageStart, pageStart + 8).map((s) => (
                <button
                  type="button"
                  key={s.first}
                  data-use={s.usage}
                  onClick={() => select(s.first)}
                >
                  {names[s.usage]}　{addresses(s.first, s.last)}
                </button>
              ))}
            </div>
            {entries.length > 8 && (
              <div className="lab-ip-line">
                <button
                  type="button"
                  disabled={!pageStart}
                  onClick={() => setPage(pageStart - 8)}
                >
                  前の範囲
                </button>
                {pageStart + 1}～{Math.min(entries.length, pageStart + 8)} /{" "}
                {entries.length} 件
                <button
                  type="button"
                  disabled={pageStart + 8 >= entries.length}
                  onClick={() => setPage(pageStart + 8)}
                >
                  次の範囲
                </button>
              </div>
            )}
          </details>
        </>
      ) : (
        size > 256 && (
          <label>
            表示する /24　
            <select
              value={base}
              onChange={(e) => select(Number(e.target.value))}
            >
              {Array.from({ length: size / 256 }, (_, i) => {
                const value = subnet.first + i * 256;
                return (
                  <option key={value} value={value}>
                    {format(value)}/24
                    {conflicts.some(
                      (s) => s.last >= value && s.first < value + 256,
                    )
                      ? "（重複あり）"
                      : ""}
                  </option>
                );
              })}
            </select>
          </label>
        )
      )}
      {size > 16 && (
        <>
          <small>
            {size > 65536 && format(base) + "/24　"}区間を選ぶと各 IP
            の用途を確認できます。
          </small>
          <div className="lab-ip-blocks" role="group" aria-label="表示する区間">
            {Array.from({ length: cells.length / 16 }, (_, i) => {
              const first = base + i * 16,
                group = cells.slice(i * 16, i * 16 + 16);
              const usage = priority.find((k) => group.includes(k))!;
              return (
                <button
                  key={first}
                  data-use={usage}
                  type="button"
                  aria-pressed={current === first}
                  onClick={() => select(first)}
                >
                  <b>
                    .{first % 256}–{(first % 256) + 15}
                  </b>
                  <span aria-hidden="true">
                    {group.map((k, j) => (
                      <i
                        key={j}
                        data-use={k}
                        data-leased={leased.has(format(first + j)) || undefined}
                      />
                    ))}
                  </span>
                  {names[usage]}
                  {group.some((k) => k !== usage && k !== "reserved")
                    ? "あり"
                    : ""}
                </button>
              );
            })}
          </div>
        </>
      )}
      <strong aria-live="polite">{addresses(current, detailEnd)}</strong>
      <div className="lab-ip-detail">
        {cells.slice(offset, offset + 16).map((k, i) => (
          <div
            key={current + i}
            data-use={k}
            aria-current={
              wide && selected === current + i && selected === target
                ? "true"
                : undefined
            }
            title={format(current + i)}
          >
            <b>.{(current + i) % 256}</b>
            {leased.has(format(current + i)) ? "● 予約済" : names[k]}
          </div>
        ))}
      </div>
      <small>
        保護は Bridge IP と上流 Gateway、予約は管理網の先頭と末尾です。
        {leased.size > 0 && "● は保存済みのラボ予約です。"}
      </small>
    </section>
  );
}
