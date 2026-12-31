import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  FormGroup,
  FormSelect,
  FormSelectOption,
  Title,
} from "@patternfly/react-core";
import { LabReference } from "./LabReference";
import { EvidenceCreate } from "./DataDownloads";
import { EvidenceImport } from "./EvidenceImport";
import { Destination, useLabs } from "./VirtualLabs";
import { InlineJob } from "./OfflineAnalysis";
import {
  LabSetup,
  LabReceiver,
  LabUpdateTarget,
  labBackend,
  LabProgress,
  LabSteps,
  type LabSource,
  useLabNavigation,
} from "./LabNavigation";

const sources: { id: LabSource; name: string; detail: string }[] = [
  {
    id: "managed",
    name: "管理中の収集結果",
    detail: "機器別の最新、日時や収集結果を指定",
  },
  {
    id: "saved",
    name: "作成済み Package",
    detail: "同じ Alred で作成した資料",
  },
  {
    id: "external",
    name: "外部 Package",
    detail: "別環境のファイルを検証して取込",
  },
  {
    id: "reference",
    name: "参照専用 Project",
    detail: "外部 Config・show ログや Package を世代ごとに管理",
  },
  { id: "imported", name: "取込済み Package", detail: "受取先で生成を再開" },
  {
    id: "clone",
    name: "既存ラボを複製",
    detail: "世代を選び、別の Project に作成",
  },
];

function SavedPackages({
  project,
  imported = false,
}: {
  project: string;
  imported?: boolean;
}) {
  const { request, open } = useLabNavigation();
  const receiver = React.useContext(LabReceiver);
  const backend = labBackend(receiver?.backend || "", "generate");
  const [items, setItems] = useState<any[]>([]),
    [selected, select] = useState("");
  const [loading, setLoading] = useState(true),
    [error, setError] = useState("");
  const [query, search] = useState("");
  const [version, refresh] = useState(0);
  useEffect(() => {
    let active = true;
    setLoading(true);
    select("");
    setItems([]);
    setError("");
    async function load() {
      const params = new URLSearchParams({
        kind: imported ? "evidence-import" : "evidence-create",
        q: query.trim(),
      });
      const found = [];
      while (active) {
        const page = await request(
          `projects/${project}/lab-activity?${params}`,
        );
        if (!active) return;
        found.push(...page.items);
        if (!page.next_before) break;
        params.set("before", String(page.next_before));
      }
      if (active) setItems(found);
    }
    const timer = window.setTimeout(
      () => {
        load()
          .catch((e) => {
            if (active) setError(e.message);
          })
          .finally(() => {
            if (active) setLoading(false);
          });
      },
      query ? 250 : 0,
    );
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [project, imported, query, version]);
  const current = items.find((v) => v.id === selected);
  return (
    <>
      <p>
        {imported
          ? "検証に成功した取込結果から選びます。"
          : "選択した Project の作成結果を開きます。作成時の対象と取得日時は変わりません。"}
        直接利用できるのはラボ生成用・秘密値除去済みの資料です。
      </p>
      <label htmlFor="lab-package-query">
        機器名、日時（ISO 8601）、Package ID またはジョブ ID
      </label>
      <input
        id="lab-package-query"
        type="search"
        maxLength={253}
        value={query}
        onChange={(e) => {
          select("");
          search(e.target.value);
        }}
      />
      <Button variant="link" onClick={() => refresh((v) => v + 1)}>
        資料を再取得
      </Button>
      {loading ? (
        <p role="status">全ページの資料を確認中…</p>
      ) : (
        !error && <p role="status">検索結果 {items.length} 件</p>
      )}
      {error && <Alert isInline variant="danger" title={error} />}
      {items.length > 0 && (
        <FormGroup
          fieldId="lab-saved-job"
          label={imported ? "取込済み資料" : "作成済み資料"}
        >
          <FormSelect
            id="lab-saved-job"
            value={selected}
            onChange={(_, v) => select(v)}
          >
            <FormSelectOption value="" label="日時とジョブ ID で選択" />
            {items.map((j) => (
              <FormSelectOption
                key={j.id}
                value={j.id}
                isDisabled={!!j.issue}
                label={[
                  j.created,
                  j.package_id,
                  j.id,
                  j.mode,
                  j.issue || j.count + " 台",
                ]
                  .filter(Boolean)
                  .join(" ／ ")}
              />
            ))}
          </FormSelect>
        </FormGroup>
      )}
      {current && (
        <p style={{ overflowWrap: "anywhere" }}>
          作成日時 {current.created} ／ 最新取得 {current.acquired || "不明"} ／{" "}
          {current.mode} ／{current.count} 台 ／ {current.classification} ／{" "}
          {current.checksum} ／ {current.package_id}
        </p>
      )}
      {!error && !items.length && !loading && <p>一致する資料がありません。</p>}
      {selected && (
        <InlineJob key={selected} ident={selected} request={request} />
      )}
      {imported && backend && !selected && !loading && !error && (
        <Button
          variant="link"
          onClick={() => open({ page: backend.inputs, project })}
        >
          機密区分の確認が必要な場合は {backend.title} の設定を開く
        </Button>
      )}
    </>
  );
}

function Receive({ external }: { external: boolean }) {
  const { request, change, project } = useLabNavigation();
  const { items, loading, error, warning, reload } = useLabs(request);
  const update = React.useContext(LabUpdateTarget);
  const [target, setTarget] = useState<string | null>(update || null),
    [setup, prepare] = useState(false);
  const choices = items.filter(
    (l) => !!labBackend(l.backend, "import") && (!external || l.can_import),
  );
  const dest = choices.find((l) => l.id === (target ?? project));
  return (
    <div className="lab-destination">
      {warning && <Alert isInline variant="warning" title={warning} />}
      {loading ? (
        <p role="status">専用 Project を確認中…</p>
      ) : error ? (
        <Alert title={error} variant="danger" isInline />
      ) : (
        <Destination
          items={choices}
          target={dest?.id || ""}
          change={(id) => {
            setTarget(id);
            prepare(false);
          }}
        />
      )}
      {external && (
        <Button
          variant="secondary"
          onClick={() => {
            prepare(!setup);
            setTarget("");
          }}
        >
          {setup ? "準備を閉じる" : "専用 Project を作成・初期化"}
        </Button>
      )}
      {setup && (
        <LabSetup
          ready={(id) => {
            prepare(false);
            reload();
            setTarget(id);
          }}
        />
      )}
      {dest?.update_reason && (
        <Alert isInline variant="warning" title={dest.update_reason} />
      )}
      {!loading &&
        !error &&
        dest &&
        !setup &&
        !dest.pending &&
        !(external && dest.update_reason) && (
          <LabReceiver.Provider value={dest}>
            <div key={dest.id}>
              <p>
                <strong>受取先：{dest.name}</strong> ／{" "}
                {dest.published ? "既存ラボの更新候補" : "新規ラボ"}
                。台帳の公開は別操作です。
              </p>
              {external ? (
                <EvidenceImport
                  lab
                  project={dest.id}
                  request={request}
                  manage={change}
                />
              ) : (
                <SavedPackages project={dest.id} imported />
              )}
            </div>
          </LabReceiver.Provider>
        )}
    </div>
  );
}

export function LabCreate({
  scope,
  update = "",
  initial = "managed",
}: {
  scope: string;
  update?: string;
  initial?: LabSource;
}) {
  const { project, projects, request, open } = useLabNavigation();
  const [source, select] = useState<LabSource>(initial);
  const [stage, setStage] = useState(1);
  const origin = projects.find((p) => p.id === project);
  const fromProject = source === "managed" || source === "saved";
  return (
    <LabUpdateTarget.Provider value={update}>
      <LabProgress.Provider value={setStage}>
        <section className="lab-create">
          <Title headingLevel="h1">ラボを作成</Title>
          {update && source !== "clone" && (
            <p>
              更新先の候補：
              {projects.find((p) => p.id === update)?.name || "利用不可"}。
              {fromProject &&
                "画面上部で別の作成元 Project を選択してください。"}
              <Button
                variant="link"
                onClick={() => open({ page: "lab-create" })}
              >
                更新先の指定を解除
              </Button>
            </p>
          )}
          {source !== "clone" && (
            <LabSteps
              current={fromProject || source === "reference" ? stage : 2}
            />
          )}
          <details>
            <summary>初めてのラボ作成　どの資料から始めますか？</summary>
            <ul>
              <li>この Alred の Project から作る場合は「管理中の収集結果」。取得済みの機器と日時を選びます。</li>
              <li>別の Alred から受け取った場合は「外部 Package」。受取先を指定して内容を検証します。</li>
              <li>Config と任意の show ログは「参照専用 Project」。提供元の資料を保管し、生成に使う世代を選びます。</li>
              <li>設定を変えて別のラボで試す場合は「既存ラボを複製」。元の世代を残し、別の Project を選びます。</li>
            </ul>
            <p>途中から再開する場合は「作成済み Package」「取込済み Package」、生成後は「ラボ一覧」で計画を選びます。再開時に転送や起動は行いません。</p>
          </details>
          <div className="lab-sources" role="group" aria-label="ラボの作成方法">
            {sources.map((s) => (
              <button
                key={s.id}
                type="button"
                aria-pressed={source === s.id}
                onClick={() => select(s.id)}
              >
                <strong>{s.name}</strong>
                <span>{s.detail}</span>
              </button>
            ))}
          </div>
          {source === "reference" && <LabReference key={project} />}
          {fromProject && (
            <>
              <p>
                <strong>作成元：{origin?.name || "未選択"}</strong>　画面上部の
                Project
                で収集元を選びます。受取先は資料を確認した後に指定します。
              </p>
              {project &&
                (source === "managed" ? (
                  <EvidenceCreate
                    key={JSON.stringify([project, scope])}
                    lab
                    project={project}
                    scope={scope}
                    request={request}
                  />
                ) : (
                  <SavedPackages key={project} project={project} />
                ))}
            </>
          )}
          {(source === "external" || source === "imported") && (
            <Receive
              key={JSON.stringify([source, project])}
              external={source === "external"}
            />
          )}
          {source === "clone" && (
            <>
              <p>
                一覧で元のラボを選び、履歴の「別ラボへ複製」を押してください。稼働先、認証、点検結果は引き継ぎません。
              </p>
              <Button onClick={() => open({ page: "lab-list" })}>
                複製元のラボと世代を選ぶ
              </Button>
            </>
          )}
        </section>
      </LabProgress.Provider>
    </LabUpdateTarget.Provider>
  );
}
