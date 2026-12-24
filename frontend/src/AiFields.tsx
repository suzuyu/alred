import React, {
  createContext,
  useContext,
  useEffect,
  useId,
  useState,
} from "react";
import {
  Button,
  FormSelect,
  FormSelectOption,
  TextInput,
  Checkbox,
  Card,
  CardBody,
  Title,
} from "@patternfly/react-core";
import type { Draft } from "./AiChat";

export type Request = (
  path: string,
  body?: object,
  revision?: number,
) => Promise<any>;
export type Access = {
  owner: boolean;
  clients: boolean;
  history: boolean;
  usage: boolean;
  grants: {
    mcp?: { tools: string[]; expires: number };
    chat?: { expires: number | null; non_expiring: boolean };
  };
};
export type Props = {
  page: string;
  admin: boolean;
  project: string;
  scope: string;
  scopeName: string;
  access?: Access;
  request: Request;
  resume: (d: Draft) => void;
  navigate: (p: string) => void;
};
export type Action = {
  title: string;
  impact: string;
  path: string;
  body: object;
  rev?: number;
  simple?: boolean;
  secret?: boolean;
  initialKey?: "virtual" | "bearer";
  testTimeout?: number;
  testMaximum?: number;
  cloud?: boolean;
  activation?: [string, string][];
  standardHttp?: boolean;
  nextStep?: string;
  proof?: true | "provider" | "model";
  danger?: boolean;
};
export type Context = Props & {
  clear: () => void;
  ask: (x: Action) => void;
  fail: (e: any) => void;
  refresh: number;
  filter: string;
  usage: (id: string) => void;
  opened: string;
};
export const Manager = createContext<Context>(null!);
export const useManager = () => useContext(Manager);
export type Row = Record<string, any>;

const toolIssues = new Map([
  [
    "format",
    "応答の構造または終了状態が不正です。推論先の API 方式を確認してください。",
  ],
  [
    "count",
    "応答候補と Tool 呼出しが各 1 件必要です。複数の候補や並列呼出しが有効になっていないか確認してください。",
  ],
  [
    "type",
    "関数呼出しの種類が不正です。モデルの Tool Calling 対応を確認してください。",
  ],
  [
    "id",
    "呼出し ID の形式が不正です。半角英数字、ハイフン、アンダースコアの 1～128 文字が必要です。",
  ],
  [
    "name",
    "要求した関数名と一致しません。health_rows を呼び出せるか確認してください。",
  ],
  [
    "arguments",
    "関数の引数が不正です。health_rows には空の JSON オブジェクト {} が必要です。",
  ],
]);

export function toolIssue(reason?: string) {
  const text = reason && toolIssues.get(reason);
  return text
    ? "合成試験の第 1 回で Tool 呼出しを拒否しました。" +
        text +
        " 合成判定は送信していません。"
    : "";
}

export function useData(path: string) {
  const { request, fail, refresh } = useManager();
  const key = path + ":" + refresh;
  const [data, set] = useState<{ key: string; value: any }>();
  useEffect(() => {
    let live = true;
    if (path)
      request(path)
        .then((value) => {
          if (live) set({ key, value });
        })
        .catch((e) => {
          if (live) fail(e);
        });
    return () => {
      live = false;
    };
  }, [key]);
  return key === data?.key ? data.value : undefined;
}
export const when = (t: number) =>
  t ? new Date(t * 1000).toLocaleString("ja-JP") : "—";
export const stamp = (date: string) =>
  date ? Math.floor(Date.parse(date) / 1000) : null;
export function dateValue(timestamp: number) {
  if (!timestamp) return "";
  const d = new Date(timestamp * 1000);
  return new Date(+d - d.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 16);
}
export const Field = ({
  label,
  value,
  on,
  type = "text",
  hint,
  required = false,
  max,
  min,
  placeholder,
}: {
  label: string;
  value: any;
  on: (value: any) => void;
  type?: string;
  hint?: string;
  required?: boolean;
  max?: number;
  min?: number;
  placeholder?: string;
}) => {
  const id = useId();
  return (
    <div className="am-field">
      <label htmlFor={id}>
        {label}
        {required ? " *" : ""}
      </label>
      <TextInput
        id={id}
        aria-label={label}
        aria-describedby={hint ? id + "-hint" : undefined}
        type={type as any}
        value={value ?? ""}
        isRequired={required}
        autoComplete={type === "password" ? "new-password" : "off"}
        min={min}
        max={max}
        placeholder={placeholder}
        onChange={(_, v) => on(type === "number" && v !== "" ? Number(v) : v)}
      />
      {hint && <small id={id + "-hint"}>{hint}</small>}
    </div>
  );
};
export const Pick = ({
  label,
  value,
  on,
  options,
}: {
  label: string;
  value: string;
  on: (v: string) => void;
  options: Record<string, string>;
}) => {
  const id = useId();
  return (
    <div className="am-field">
      <label htmlFor={id}>{label}</label>
      <FormSelect
        id={id}
        aria-label={label}
        value={value}
        onChange={(_, v) => on(v)}
      >
        {Object.entries(options).map(([v, title]) => (
          <FormSelectOption key={v} value={v} label={title} />
        ))}
      </FormSelect>
    </div>
  );
};
export function Check({
  label,
  value,
  on,
}: {
  label: string;
  value: boolean;
  on: (v: boolean) => void;
}) {
  const id = useId();
  return (
    <Checkbox
      id={id}
      label={label}
      isChecked={!!value}
      onChange={(_, v) => on(v)}
    />
  );
}
export function Multi({
  title,
  options,
  values,
  on,
}: {
  title: string;
  options: Record<string, string>;
  values: string[];
  on: (v: string[]) => void;
}) {
  const [q, set] = useState("");
  const items = Object.entries(options);
  return (
    <fieldset className="am-choices">
      <legend>
        {title}（{values.length}）
      </legend>
      {items.length > 8 && (
        <Field label={title + "を検索"} value={q} on={set} />
      )}
      {items.length === 0 && <small>選択候補がありません。</small>}
      {items
        .filter(([id, n]) => (n + id).toLowerCase().includes(q.toLowerCase()))
        .map(([id, n]) => (
          <Check
            key={id}
            label={n}
            value={values.includes(id)}
            on={(v) => on(v ? [...values, id] : values.filter((x) => x !== id))}
          />
        ))}
    </fieldset>
  );
}
export function Box({
  title,
  children,
}: {
  title?: string;
  children: React.ReactNode;
}) {
  return (
    <Card>
      <CardBody>
        <div className="am-stack">
          {title && (
            <Title headingLevel="h2" size="lg">
              {title}
            </Title>
          )}
          {children}
        </div>
      </CardBody>
    </Card>
  );
}
export function Entries({
  items,
  render,
  empty = "該当する項目がありません。",
}: {
  items: Row[];
  render: (row: Row) => React.ReactNode;
  empty?: string;
}) {
  const [q, set] = useState("");
  const [start, move] = useState(0);
  const filtered = items.filter((i) =>
    JSON.stringify(i).toLowerCase().includes(q.trim().toLowerCase()),
  );
  const offset = start < filtered.length ? start : 0;
  return (
    <>
      {(items.length > 5 || q) && (
        <div className="am-actions">
          <Field
            label="一覧を検索"
            value={q}
            on={(v) => {
              set(v);
              move(0);
            }}
          />
          <span>{filtered.length} 件</span>
          <Button
            variant="link"
            isDisabled={!offset}
            onClick={() => move(offset - 10)}
          >
            前へ
          </Button>
          <Button
            variant="link"
            isDisabled={offset + 10 >= filtered.length}
            onClick={() => move(offset + 10)}
          >
            次へ
          </Button>
        </div>
      )}
      {filtered.length ? (
        filtered
          .slice(offset, offset + 10)
          .map((r, i) => (
            <React.Fragment key={r.id || r.revision || i}>
              {render(r)}
            </React.Fragment>
          ))
      ) : (
        <p>{empty}</p>
      )}
    </>
  );
}
export const tools = {
  scope_list: "操作範囲の確認",
  health_list: "合成 Health 一覧",
  health_rows: "合成 Health の判定行",
};
export const names = (rows: Row[], field: string) =>
  Object.fromEntries(rows.map((r) => [r.id, r[field]]));

export function usd(micro: number) {
  if (!Number.isSafeInteger(micro) || micro < 0) return "—";
  const digits = String(micro).padStart(7, "0");
  const fraction = digits.slice(-6).replace(/0+$/, "");
  return digits.slice(0, -6) + (fraction ? "." + fraction : "");
}

export function Budget({
  label,
  value,
  on,
  optional = false,
  positive = false,
}: {
  label: string;
  value?: number | null;
  on: (amount: number | null) => void;
  optional?: boolean;
  positive?: boolean;
}) {
  const [text, setText] = useState(value == null ? "" : usd(value));
  function parse(value: string) {
    if (optional && value === "") return null;
    if (!/^(?:\d{1,10}(?:\.\d{0,6})?|\.\d{1,6})$/.test(value)) return undefined;
    const [whole, part = ""] = value.split(".");
    const amount = Number(whole) * 1000000 + Number(part.padEnd(6, "0"));
    return Number.isSafeInteger(amount) &&
      amount <= 10 ** 15 &&
      amount >= (positive ? 1 : 0)
      ? amount
      : undefined;
  }
  const valid = parse(text) !== undefined;
  const id = useId();
  return (
    <div className="am-field">
      <label htmlFor={id}>
        {label}
        {optional ? "" : " *"}
      </label>
      <TextInput
        id={id}
        aria-label={label}
        aria-describedby={id + "-help"}
        isRequired={!optional}
        validated={valid ? "default" : "error"}
        value={text}
        type="text"
        inputMode="decimal"
        onChange={(_, s) => {
          setText(s);
          const amount = parse(s);
          if (amount !== undefined) on(amount);
        }}
      />
      <small
        id={id + "-help"}
        data-invalid-budget={!valid}
        role={valid ? undefined : "alert"}
      >
        {valid
          ? "USD で入力します。例　10 または 0.25" +
            (positive
              ? ""
              : optional
                ? "。空欄は追加制限なし。"
                : "。累積上限。0 は有料推論を停止。")
          : "小数 6 桁以内、" +
            (positive ? "0 より大きく" : "0 以上、") +
            "10 億 USD 以下で入力してください。"}
      </small>
    </div>
  );
}
