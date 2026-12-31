import React, { createContext, useContext, useState } from "react";
import {
  Alert,
  Button,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
} from "@patternfly/react-core";

// Only registered backends can receive a handoff. New backends own their
// generation pages and settings; the source picker never interprets them.
export const containerlab = {
  id: "containerlab",
  title: "Containerlab",
  inputs: "lab-project",
  capabilities: ["import", "generate", "clone", "inspect"] as const,
  pages: [
    ["lab-project", "入力・生成"],
    ["lab-composition", "追加構成"],
    ["lab-endpoints", "サーバー・クラスタ"],
  ],
} as const;
export const labBackends = [containerlab] as const;
export function labBackend(
  id: string,
  action: (typeof containerlab.capabilities)[number],
) {
  return labBackends.find(
    (b) => b.id === id && b.capabilities.includes(action),
  );
}
export const LabUpdateTarget = createContext("");
export const LabReceiver = createContext<{
  id: string;
  backend: string;
  name: string;
} | null>(null);
export const LabProgress = createContext<((stage: number) => void) | null>(
  null,
);
export function LabSteps({ current }: { current: number }) {
  return (
    <ol className="lab-steps" aria-label="ラボ作成の進捗">
      {["資料の選択", "受取先・取込", "生成条件", "差分・台帳公開"].map(
        (name, i) => (
          <li key={name} aria-current={current === i + 1 ? "step" : undefined}>
            <span>{i + 1}</span>
            {name}
          </li>
        ),
      )}
    </ol>
  );
}
export type LabSource =
  | "managed"
  | "saved"
  | "external"
  | "imported"
  | "clone"
  | "reference";
export type LabRoute = {
  page: string;
  project?: string;
  source?: LabSource;
  update?: string;
  imported?: string;
  resumeDraft?: boolean;
  editPlan?: string;
  regenerate?: boolean;
  resetConditions?: boolean;
  restore?: boolean;
};
export type Request = (path: string, body?: object) => Promise<any>;
/** Resolve a lost response with a read-only lookup. Never repeat the mutation. */
export async function labJob(
  send: Request,
  path: string,
  body: { request_key: string; [key: string]: unknown },
  lookup = send,
) {
  try {
    return await send(path, body);
  } catch (error: any) {
    if (error.status && error.status < 500) throw error;
    const project = path.split("/")[1];
    try {
      const job = await lookup(`projects/${project}/lab-receipt`, {
        request_key: body.request_key,
      });
      if (job.project_id === project) return job;
    } catch {
      // The earlier operation might still commit. Keep the key for reconciliation.
    }
    throw Error(
      "受付結果が不明です。再送せず、ラボ一覧の「実行履歴・再開」で照合してください。受付キー " +
        body.request_key,
    );
  }
}
type Context = {
  project: string;
  projects: { id: string; name: string; roles: string[] }[];
  admin: boolean;
  username: string;
  request: Request;
  change: (path: string, body: object, revision?: number) => Promise<any>;
  openServerSetting?: (server: string, page: "images" | "network" | "diagnosis" | "kind", nodeImage?: string) => void;
  open: (route: LabRoute) => void;
};
export const LabNavigation = createContext<Context | null>(null);
export function useLabNavigation() {
  const ctx = useContext(LabNavigation);
  if (!ctx) throw new Error("Missing LabNavigation");
  return ctx;
}

export function LabSetup({
  ready,
  reference = false,
}: {
  ready: (id: string) => void;
  reference?: boolean;
}) {
  const environment = reference ? "reference" : "lab";
  const { projects, admin, username, request, change } = useLabNavigation();
  const [existing, setExisting] = useState("");
  const [directory, setDirectory] = useState(""),
    [name, setName] = useState("");
  const [password, setPassword] = useState(""),
    [reason, setReason] = useState("");
  const [preview, setPreview] = useState<any>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [created, setCreated] = useState("");
  function reset() {
    setError("");
    setPreview(null);
    setPassword("");
    setReason("");
  }
  async function submit() {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      if (!preview) {
        if (existing) {
          const info = await request("projects/" + existing + "/inventory");
          if (
            !info.can_manage ||
            info.environment !== environment ||
            info.initialized
          )
            throw Error(
              `環境 ${environment} の未初期化 Project を選択してください。通常の台帳や既存ラボは変更できません。`,
            );
          setPreview(info);
        } else if (admin) {
          const q = new URLSearchParams({
            directory: directory.trim().startsWith("projects/")
              ? directory.trim()
              : "projects/" + directory.trim(),
            mode: "create",
          });
          setPreview(await request("admin/projects/directory?" + q));
        }
      } else if (!existing && admin) {
        const r = await change("admin/projects", {
          directory: preview.directory,
          mode: "create",
          expected_root: preview.root,
          name: name.trim(),
          environment,
          owner_username: username,
          current_password: password,
          reason,
        });
        reset();
        setCreated(r.id);
        setExisting(r.id);
        const info = await request("projects/" + r.id + "/inventory");
        if (
          !info.can_manage ||
          info.environment !== environment ||
          info.initialized
        )
          throw Error("登録済み Project を再確認してください。");
        setPreview(info);
      } else if (existing) {
        await change(
          "projects/" + existing + "/initialize",
          {
            revision: preview.revision,
            ...(reference
              ? { reference_only: true }
              : { backend: containerlab.id }),
            current_password: password,
            reason,
          },
          preview.revision,
        );
        reset();
        ready(existing);
      }
    } catch (e) {
      setError(
        (e as Error).message +
          (preview
            ? " 状態を確認してから再操作してください。自動再送はしません。"
            : ""),
      );
      setPreview(null);
    } finally {
      setPassword("");
      setBusy(false);
    }
  }
  return (
    <fieldset disabled={busy} className="lab-setup">
      <legend>
        {reference ? "参照専用 Project の登録" : "ラボの作成先を準備"}
      </legend>
      {reference ? (
        <p>
          商用資料を世代ごとに保管する作成元です。ここから機器には接続できません。
        </p>
      ) : (
        <>
          <p>
            作成元の資料を受け取り、ラボの機器台帳と実行履歴を管理する Project
            を用意します。ラボごとに 1 つ必要です。
          </p>
          <p>
            環境は lab、基盤は Containerlab です。台帳の公開や起動は行いません。
          </p>
        </>
      )}
      {!admin && reference && (
        <p>
          参照専用 Project
          の登録と初期化は管理者に依頼してください。完了後に「ラボを作成」から作成元を選び直してください。
        </p>
      )}
      {!admin && !reference && (
        <p>
          新規登録は管理者に依頼してください。オーナーは登録済みの空の Project
          を初期化できます。
        </p>
      )}
      {created && (
        <p role="status">
          「{name}」を登録しました。初期化には改めて確認が必要です。
        </p>
      )}
      <FormGroup
        label={reference ? "資料の登録先" : "ラボの作成先"}
        fieldId="lab-prepare"
      >
        <FormSelect
          id="lab-prepare"
          value={existing}
          onChange={(_, v) => {
            reset();
            setExisting(v);
            setCreated("");
          }}
        >
          <FormSelectOption
            value=""
            label={
              admin
                ? reference
                  ? "新しい参照専用 Project を作る"
                  : "新しいラボ用 Project を作る"
                : "登録済みの空の Project を選択"
            }
          />
          {projects
            .filter((p) => p.roles.includes("owner") || p.id === created)
            .map((p) => (
              <FormSelectOption
                key={p.id}
                value={p.id}
                label={p.name + " ／ " + p.id}
              />
            ))}
        </FormSelect>
      </FormGroup>
      {!existing && admin && (
        <>
          <p>最初のオーナーは {username} です。</p>
          <FormGroup fieldId="lab-project-name" label="新規 Project 名">
            <TextInput
              id="lab-project-name"
              value={name}
              onChange={(_, v) => {
                reset();
                setName(v);
              }}
            />
          </FormGroup>
          <FormGroup
            fieldId="lab-directory"
            label="新規ディレクトリ名（projects/ 配下）"
          >
            <TextInput
              id="lab-directory"
              placeholder="例 lab-a（英数字で始まる英数字・ハイフン・アンダースコア）"
              value={directory}
              onChange={(_, v) => {
                reset();
                setDirectory(v);
              }}
            />
          </FormGroup>
        </>
      )}
      {preview && (
        <>
          <p>
            対象：{preview.name || name} ／ {preview.root}
          </p>
          <FormGroup fieldId="lab-setup-password" label="現在のパスワード">
            <TextInput
              type="password"
              autoComplete="current-password"
              id="lab-setup-password"
              value={password}
              onChange={(_, v) => setPassword(v)}
            />
          </FormGroup>
          <FormGroup fieldId="lab-setup-reason" label="変更理由">
            <TextInput
              id="lab-setup-reason"
              value={reason}
              onChange={(_, v) => setReason(v)}
            />
          </FormGroup>
        </>
      )}
      {error && <Alert title={error} variant="danger" isInline />}
      <Button
        isDisabled={
          busy ||
          (reference && !admin) ||
          (!existing && (!admin || !directory.trim() || !name.trim())) ||
          (!!preview && (!password || !reason.trim()))
        }
        onClick={() => void submit()}
      >
        {preview
          ? existing
            ? reference
              ? "参照専用 Project として初期化"
              : "Containerlab Project として初期化"
            : "Project を作成・登録"
          : existing
            ? "初期化先を確認"
            : "作成先を確認"}
      </Button>
    </fieldset>
  );
}
