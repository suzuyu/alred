import React, { useState } from "react";
import { Button, Label, Alert } from "@patternfly/react-core";
import {
  Row,
  Box,
  Entries,
  Check,
  Field,
  Pick,
  Multi,
  tools,
  when,
  stamp,
  dateValue,
  useData,
  useManager,
} from "./AiFields";

import { goals } from "./AiChat";

function deadline(r: Row) {
  if (r.non_expiring) return "無期限";
  if (!r.expires) return "期限不明（要再設定）";
  return (
    (r.expires * 1000 <= Date.now() ? "期限切れ " : "期限付き ") +
    new Date(r.expires * 1000).toLocaleString("ja-JP", {
      timeZoneName: "longOffset",
    })
  );
}
export function Delegation() {
  const { project, scope, scopeName, ask } = useManager();
  const path = "projects/" + project + "/ai/grants";
  const data = useData(path);
  const [v, set] = useState<Row>();
  if (!data) return null;
  const selected = (r: Row): Row[] =>
    data.models.filter((m: Row) => r.models.includes(m.id));
  const limited = (r: Row) =>
    r.cloud ||
    r.tools.length > 0 ||
    selected(r).some((m) => m.deployment === "cloud");
  const unlimited = (r: Row) =>
    r.local && !limited(r) && selected(r).length > 0;
  const choose = (k: string) => (x: any) => {
    const next: Row = { ...v, [k]: x };
    if (k === "models")
      next.cloud_questions = next.cloud_questions.filter((id: string) =>
        x.includes(id),
      );
    if (k === "cloud" && !x) next.cloud_questions = [];
    if (k === "models")
      next.http_standard = next.http_standard.filter((id: string) =>
        x.includes(id),
      );
    if (["cloud", "free", "local", "models"].includes(k)) {
      next.survey_access = (next.survey_access ?? []).filter(
        (id: string) => next.free && next.local && next.models.includes(id),
      );
      next.health_access = Object.fromEntries(
        selected(next)
          .filter((m) =>
            m.deployment === "cloud" ? next.cloud : next.free && next.local,
          )
          .map((m) => [m.id, next.health_access?.[m.id] ?? 0]),
      );
    }
    next.sanitized_evidence = Object.fromEntries(
      selected(next).map((m) => [
        m.id,
        next.health_access?.[m.id] === 4 && !!next.sanitized_evidence?.[m.id],
      ]),
    );
    if (!unlimited(next) && next.duration === "never") next.duration = "";
    if (!next.revision && !next.duration && unlimited(next))
      next.duration = "never";
    set(next);
  };
  const standard = v ? selected(v).filter((m) => m.standard_http) : [];
  const cloudModels = v ? selected(v).filter((m) => m.cloud_questions) : [];
  const describe = (m: Row) =>
    m.provider +
    " / " +
    m.name +
    " ・ " +
    m.deployment +
    (m.standard_http ? "（平文・通常利用）" : "");
  const access = (m: Row) =>
    m.purposes
      .filter(
        (k: string) =>
          !["free", "help", "improve"].includes(k) ||
          (m.deployment === "cloud"
            ? v?.cloud_questions.includes(m.id)
            : v?.manual && v.free),
      )
      .map((k: keyof typeof goals) => goals[k])
      .join("、") || "利用できる目的なし";
  const missing =
    v &&
    (selected(v).some((m) => !v[m.deployment]) ||
      cloudModels.some(
        (m) =>
          m.purposes.every((p: string) =>
            ["free", "help", "improve"].includes(p),
          ) && !v.cloud_questions.includes(m.id),
      ) ||
      (v.free && !v.local) ||
      (v.manual && !v.free) ||
      standard.some((m) => !v.free || !v.http_standard.includes(m.id)));
  const states: Record<string, string> = {
    local: "Local を許可",
    cloud: "Cloud を許可（質問はモデル別に指定）",
    free: "Local で自由文を許可",
    manual: "Local で公開マニュアルの相談を許可",
  };
  const options = Object.fromEntries(
    data.models.map((r: Row) => [r.id, describe(r)]),
  );
  const empty = {
    subject: "",
    models: [],
    tools: [],
    synthetic: [],
    scope,
    duration: "",
    http_standard: [],
    cloud_questions: [],
    survey_access: [],
    health_access: {},
  };
  return (
    <>
      <Box title={"操作範囲　" + scopeName}>
        <p>
          画面上部で選択した範囲に限定します。既存の閲覧権限、推論先とモデルの利用条件を超える許可は付与できません。委任を編集しても、本人が現在も閲覧できる資料の会話履歴は保存期限まで表示されます。追加質問には変更後の委任が適用されます。
        </p>
        {!v && <Button onClick={() => set(empty)}>委任を追加</Button>}
        {v && (
          <>
            {v.revision ? (
              <strong>{data.users[v.subject] || "利用不可"}</strong>
            ) : (
              <Pick
                label="委任する利用者"
                value={v.subject}
                options={{ "": "選択してください", ...data.users }}
                on={choose("subject")}
              />
            )}
            <Pick
              label="委任の有効期限"
              value={v.duration}
              on={choose("duration")}
              options={{
                "": "選択してください",
                ...(unlimited(v)
                  ? { never: "無期限（取り消すまで有効）" }
                  : {}),
                d30: "30 日",
                d90: "90 日",
                d180: "180 日",
                d365: "1 年（365 日）",
                date: "日時を指定",
              }}
            />
            {v.duration === "date" && (
              <>
                <Field
                  label="満了日時"
                  type="datetime-local"
                  required
                  value={dateValue(v.expires)}
                  on={(d) => choose("expires")(stamp(d))}
                />
                <p>
                  {deadline({ expires: v.expires })}
                  。未来の日時を指定してください。
                </p>
              </>
            )}
            <small>
              {limited(v)
                ? "Cloud または MCP を含む委任には期限が必要です。"
                : "Local と Local モデルだけを選ぶと無期限を選択できます。"}
              無期限でも API Key とログインの期限は変わりません。
            </small>
            <div className="am-grid">
              {Object.entries(states).map(([k, title]) => (
                <Check key={k} label={title} value={v[k]} on={choose(k)} />
              ))}
            </div>
            <Multi
              title="モデル"
              options={options}
              values={v.models}
              on={choose("models")}
            />
            {selected(v)
              .filter((m) =>
                m.purposes.some((p: string) =>
                  ["inspect", "investigate", "compare"].includes(p),
                ),
              )
              .map((m) => (
                <div key={"health" + m.id}>
                  {m.survey_cap && v.local && v.free && (
                    <Check
                      label={
                        m.name +
                        " で保存資料の調査を許可（自由質問の調査計画を含む。質問文と調査方法のみ Local に送信）"
                      }
                      value={v.survey_access?.includes(m.id) ?? false}
                      on={(checked: boolean) =>
                        choose("survey_access")(
                          checked
                            ? [...(v.survey_access ?? []), m.id]
                            : v.survey_access.filter(
                                (id: string) => id !== m.id,
                              ),
                        )
                      }
                    />
                  )}
                  {m.health_limits && (
                    <small style={{ display: "block" }}>
                      保存済み Health の開示上限　
                      {Object.entries(m.health_limits)
                        .map(([k, n]) => k + " L" + n)
                        .join(" ／ ")}
                      　→ 利用上限 L{m.health_cap}
                      {m.health_cap < 4 && (
                        <>
                          （制限箇所　
                          {Object.entries(m.health_limits)
                            .filter(([, n]) => n === m.health_cap)
                            .map(([k]) => k)
                            .join("・")}
                          。「alred 設定」の「AI 設定」を確認してください）
                        </>
                      )}
                    </small>
                  )}
                  {m.health_cap > 0 &&
                  (m.deployment === "cloud" ? v.cloud : v.local && v.free) ? (
                    <>
                      <Pick
                        label={
                          "保存済み Health の追加開示（" +
                          m.provider +
                          " / " +
                          m.name +
                          "）"
                        }
                        value={String(v.health_access?.[m.id] ?? 0)}
                        options={Object.fromEntries(
                          [
                            "追加許可なし",
                            "L1　仮名・判定・件数",
                            "L2　仮名・検査分類・実測値",
                            "L3　実名・IF・対応するピア IP",
                            "L4　実名・保存原本の抜粋・前の回答",
                          ]
                            .slice(0, m.health_cap + 1)
                            .map((label, i) => [i, label]),
                        )}
                        on={(level) =>
                          choose("health_access")({
                            ...v.health_access,
                            [m.id]: Number(level),
                          })
                        }
                      />
                      {v.health_access?.[m.id] === 4 ? (
                        <>
                          <strong>
                            調査資料の追加を許可します。実名、設定・ログの抜粋、前の回答を送信できます。
                          </strong>
                          <Check
                            label="秘密値除去版の Config・show・ログの追加を許可（機器全体・複数機器を含む）"
                            value={!!v.sanitized_evidence?.[m.id]}
                            on={(checked: boolean) =>
                              choose("sanitized_evidence")({
                                ...v.sanitized_evidence,
                                [m.id]: checked,
                              })
                            }
                          />
                          <small>
                            機器名、IP、構成情報、自由記述が残る場合があります。送信先と通信方式を確認してください。
                          </small>
                        </>
                      ) : (
                        v.health_access?.[m.id] >= 2 && (
                          <Check
                            label="調査資料の追加を許可（ポート別カウンター・過去比較）"
                            value={!!v.diagnostics?.[m.id]}
                            on={(checked: boolean) =>
                              choose("diagnostics")({
                                ...v.diagnostics,
                                [m.id]: checked,
                              })
                            }
                          />
                        )
                      )}
                      <small>
                        現在の操作範囲だけに適用します。
                        {m.deployment === "cloud"
                          ? "実際の点検結果を外部に送信する権限です。"
                          : "従来の自由文利用とは別に検査情報の送信範囲を設定します。"}{" "}
                        仮名でも構成を推測される可能性があります。
                      </small>
                    </>
                  ) : (
                    <small>
                      {m.name} の追加開示には上位の開示上限と利用区分（Local
                      は自由文も許可）を確認してください。
                    </small>
                  )}
                </div>
              ))}
            {cloudModels.map((m) => (
              <div key={m.id}>
                {scope === project && v.cloud ? (
                  <>
                    <Check
                      label={
                        "Cloud 質問を許可（" +
                        m.provider +
                        " / " +
                        m.name +
                        "）"
                      }
                      value={v.cloud_questions.includes(m.id)}
                      on={(yes) =>
                        choose("cloud_questions")(
                          yes
                            ? [...v.cloud_questions, m.id]
                            : v.cloud_questions.filter(
                                (id: string) => id !== m.id,
                              ),
                        )
                      }
                    />
                    <p>
                      質問と、資料相談の場合は公開抜粋を外部送信します。現在の許可範囲　
                      {access(m)}
                    </p>
                  </>
                ) : (
                  <p>
                    Cloud 質問には Project 全体で「Cloud
                    を許可」と期限の設定が必要です。
                  </p>
                )}
              </div>
            ))}
            {standard.map((m) => (
              <div key={m.id}>
                <Check
                  label={
                    "このモデルで Local HTTP の通常利用を許可（" +
                    m.provider +
                    " / " +
                    m.name +
                    "）"
                  }
                  value={v.http_standard.includes(m.id)}
                  on={(yes) =>
                    choose("http_standard")(
                      yes
                        ? [...v.http_standard, m.id]
                        : v.http_standard.filter((id: string) => id !== m.id),
                    )
                  }
                />
                <p>
                  平文通信です。Local
                  と自由文の許可が必要です。資料の相談にはマニュアルも許可してください。対象は閲覧できる公開章・保存判定に限ります。利用目的　
                  {access(m)} ・ 推論先の版 {m.provider_revision} ・ モデルの版{" "}
                  {m.model_revision}
                </p>
              </div>
            ))}
            <Multi
              title="MCP 参照 Tool"
              options={tools}
              values={v.tools}
              on={choose("tools")}
            />
            <Multi
              title="外部開示を許可する合成結果"
              options={Object.fromEntries(
                data.synthetic.map((id: string) => [id, id]),
              )}
              values={v.synthetic}
              on={choose("synthetic")}
            />
            <small>
              Chat はモデルと区分の両方が必要です。Local
              の資料相談には自由文と公開マニュアルの許可、Cloud
              の質問にはモデル別の許可が必要です。MCP だけの委任もできます。
            </small>
            {missing && (
              <p>モデルの区分、自由文と通常利用の許可を確認してください。</p>
            )}
            <div className="am-actions">
              <Button
                isDisabled={
                  !v.subject ||
                  !!v.models.length !== !!(v.local || v.cloud) ||
                  missing ||
                  !v.duration ||
                  (v.duration === "date" && !(v.expires * 1000 > Date.now())) ||
                  !(v.models.length || v.tools.length)
                }
                onClick={() => {
                  const non_expiring = v.duration === "never";
                  const expires = non_expiring
                    ? null
                    : v.duration === "date"
                      ? v.expires
                      : Math.floor(Date.now() / 1000) +
                        Number(v.duration.slice(1)) * 86400;
                  ask({
                    title: "個別委任の保存",
                    path,
                    rev: v.revision || 0,
                    impact:
                      data.users[v.subject] +
                      " ・ " +
                      scopeName +
                      " ・ " +
                      (v.revision ? v.previous + " → " : "") +
                      deadline({ non_expiring, expires }) +
                      "。モデル " +
                      (selected(v)
                        .map(
                          (m) =>
                            describe(m) +
                            (v.survey_access?.includes(m.id)
                              ? " ・ 保存資料の調査を許可"
                              : "") +
                            (v.health_access?.[m.id]
                              ? " ・ 保存済み Health L" +
                                v.health_access[m.id] +
                                (v.health_access[m.id] === 4
                                  ? " ・ 実名・設定やログの抜粋・前の回答" +
                                    (v.sanitized_evidence?.[m.id]
                                      ? " ・ 秘密値除去版（機器全体・複数機器を含む）"
                                      : "")
                                  : v.health_access[m.id] >= 2 &&
                                      v.diagnostics?.[m.id]
                                    ? " ・ カウンターと過去比較"
                                    : "") +
                                (m.deployment === "cloud"
                                  ? "（実データの外部送信）"
                                  : "")
                              : "") +
                            (m.standard_http || m.cloud_questions
                              ? " ・ " + access(m)
                              : ""),
                        )
                        .join("、") || "なし") +
                      "。Tool " +
                      (v.tools.join("、") || "なし") +
                      "。合成結果 " +
                      v.synthetic.length +
                      " 件。変更前の一時会話・送信確認・関連資格は失効します。保存履歴は現在の閲覧権限で表示します。無期限でも API Key とログインの期限は変わりません。",
                    body: {
                      subject: v.subject,
                      scope,
                      expires,
                      non_expiring,
                      survey_access: selected(v)
                        .filter((m) => v.survey_access?.includes(m.id))
                        .map((m) => ({
                          model: m.id,
                          model_revision: m.model_revision,
                          provider_revision: m.provider_revision,
                          policy_revision: m.policy_revision,
                        })),
                      health_access: selected(v)
                        .filter((m) => v.health_access?.[m.id] > 0)
                        .map((m) => ({
                          model: m.id,
                          level: v.health_access[m.id],
                          sanitized_evidence:
                            v.health_access[m.id] === 4 &&
                            !!v.sanitized_evidence?.[m.id],
                          diagnostics:
                            v.health_access[m.id] === 4 ||
                            (v.health_access[m.id] >= 2 &&
                              !!v.diagnostics?.[m.id]),
                          model_revision: m.model_revision,
                          provider_revision: m.provider_revision,
                          policy_revision: m.policy_revision,
                        })),
                      cloud_questions: cloudModels
                        .filter((m) => v.cloud_questions.includes(m.id))
                        .map((m) => ({
                          model: m.id,
                          provider_revision: m.provider_revision,
                          model_revision: m.model_revision,
                        })),
                      http_standard: standard.map((m) => ({
                        model: m.id,
                        provider_revision: m.provider_revision,
                        model_revision: m.model_revision,
                      })),
                      local: v.local,
                      cloud: v.cloud,
                      free: v.free,
                      manual: v.manual,
                      models: v.models,
                      tools: v.tools,
                      synthetic: v.synthetic,
                    },
                  });
                }}
              >
                委任内容を確認
              </Button>
              <Button variant="link" onClick={() => set(undefined)}>
                キャンセル
              </Button>
            </div>
          </>
        )}
      </Box>
      <Entries
        items={data.items.filter((r: Row) => r.scope === scope)}
        render={(r) => (
          <Box title={data.users[r.subject] || "利用不可"}>
            <p>
              {deadline(r)} ・{" "}
              {r.models
                .map((id: string) => options[id] || "無効なモデル")
                .join("、")}{" "}
              ・ {r.tools.join("、")}
              {Object.entries(r.health_access ?? {}).map(([id, level]) => (
                <p key={id}>
                  保存済み Health L{String(level)} ・ {options[id]}
                  {r.diagnostics?.[id] ? " ・ 調査資料の追加可" : ""}
                  {r.sanitized_evidence?.[id] && " ・ 秘密値除去版の追加可"}
                </p>
              ))}
              {r.cloud_questions?.length > 0 &&
                " ・ Cloud 質問可　" +
                  r.cloud_questions.map((id: string) => options[id]).join("、")}
            </p>
            {(r.models.some((id: string) => !options[id]) ||
              selected(r).some(
                (m) => m.standard_http && !r.http_standard.includes(m.id),
              )) && (
              <p>
                モデルが無効または通常利用の再確認が必要です。無効なモデルは再保存時に除外されます。
              </p>
            )}
            <div className="am-actions">
              <Button
                variant="secondary"
                onClick={() =>
                  set({
                    ...r,
                    cloud_questions: r.cloud_questions ?? [],
                    previous: deadline(r),
                    duration: r.non_expiring ? "never" : "date",
                    models: r.models.filter((id: string) => options[id]),
                  })
                }
              >
                編集
              </Button>
              <Button
                variant="link"
                isDanger
                onClick={() =>
                  ask({
                    title: "委任の取消",
                    path,
                    rev: r.revision,
                    body: { scope, subject: r.subject, revoke: true },
                    danger: true,
                    impact: scopeName + " の委任と関連資格を取り消します。",
                  })
                }
              >
                取り消す
              </Button>
            </div>
          </Box>
        )}
      />
    </>
  );
}

function Connection({
  row,
  data,
  edit,
}: {
  row: Row;
  data: Row;
  edit: (r: Row) => void;
}) {
  const { scope, project, ask } = useManager();
  const [ttl, life] = useState("3600");
  const [reason, why] = useState("");
  const path = "ai/clients/" + row.id + "/",
    rev = row.revision;
  const owner = row.mine && row.project === project && row.scope === scope;
  const c = row.credential;
  const duration: Record<string, string> = {
    3600: "短期 1 時間",
    28800: "短期 8 時間",
    86400: "短期 24 時間",
  };
  for (const days of [7, 30, 90, 180, 365])
    if (days <= data.pat_days) duration[days * 86400] = "PAT " + days + " 日";
  const choices = Object.fromEntries(
    Object.entries(duration).filter(([t]) => +t + data.now <= row.until),
  );
  const valid = c && !c.revoked && c.expires > data.now;
  return (
    <Box>
      <div className="am-header">
        <strong>
          {row.label} ・ {row.kind}
        </strong>
        <Label color={row.enabled ? "green" : "grey"}>
          {row.enabled ? "有効" : "無効"}
        </Label>
      </div>
      <small>
        {row.mine ? "本人" : "管理対象 " + row.subject} ・ 操作範囲 {row.scope}{" "}
        ・ {row.tools.join(" / ")}
      </small>
      {c && (
        <p>
          {c.kind === "pat" ? "PAT" : "短期資格"} ・{" "}
          {c.revoked ? "失効済み" : valid ? "有効" : "期限切れ"} ・ 期限{" "}
          {when(c.expires)} ・ 最終利用 {when(c.last_used)}
        </p>
      )}
      {valid && c.expires - data.now < 86400 && (
        <Alert
          variant="warning"
          isInline
          title="資格の期限まで 24 時間未満です。"
        />
      )}
      <div className="am-actions">
        {owner && (
          <Button variant="secondary" onClick={() => edit(row)}>
            編集
          </Button>
        )}
        {(owner || row.enabled) && (
          <Button
            variant="secondary"
            isDisabled={!row.enabled && !row.until}
            onClick={() =>
              ask({
                title: row.enabled ? "接続の無効化" : "接続の有効化",
                path: path + "state",
                rev,
                body: { enabled: !row.enabled },
                impact:
                  row.label +
                  " ・ " +
                  (row.enabled
                    ? "発行済み資格を失効します。"
                    : "利用権限と期限を再確認します。資格発行は別操作です。"),
                danger: !!row.enabled,
              })
            }
          >
            {row.enabled ? "無効化" : "有効化"}
          </Button>
        )}
        {valid && (
          <Button
            variant="link"
            isDanger
            onClick={() =>
              ask({
                title: "資格の失効",
                path: path + "tokens/" + c.id + "/revoke",
                rev,
                body: {},
                impact: row.label + " の現在の資格が使えなくなります。",
                danger: true,
              })
            }
          >
            資格を失効
          </Button>
        )}
      </div>
      {owner &&
        row.enabled &&
        (choices[ttl] ? (
          <>
            <div className="am-grid">
              <Pick
                label="資格の有効期間"
                value={ttl}
                on={life}
                options={choices}
              />
              {+ttl >= 90 * 86400 && (
                <Pick
                  label="長期発行の理由"
                  value={reason}
                  options={{
                    "": "選択してください",
                    operations: "継続運用",
                    integration: "継続連携",
                  }}
                  on={why}
                />
              )}
            </div>
            <small>
              上限は委任期限・端末期限・管理設定の最短です。無期限は選べません。更新時に旧資格は失効します。
            </small>
            <Button
              isDisabled={+ttl >= 90 * 86400 && !reason}
              onClick={() =>
                ask({
                  title: "資格の発行",
                  path: path + "tokens",
                  rev,
                  impact:
                    row.label +
                    " ・ " +
                    duration[ttl] +
                    "。新しい資格は一度だけ表示されます。",
                  body: {
                    kind: +ttl > 86400 ? "pat" : "short",
                    ttl_seconds: +ttl,
                    request_key: crypto.randomUUID(),
                    reason,
                  },
                })
              }
            >
              {valid ? "資格を更新" : "資格を発行"}
            </Button>
          </>
        ) : (
          <p>委任と端末の有効期限を確認してください。</p>
        ))}
    </Box>
  );
}

export function Clients() {
  const { access, admin, project, scope, scopeName, ask } = useManager();
  const [all, include] = useState(false);
  const data = useData("ai/clients?all_clients=" + all);
  const [v, set] = useState<Row>();
  const grant = access?.grants.mcp;
  const choices = Object.fromEntries(
    Object.entries(tools).filter(([k]) => grant?.tools.includes(k)),
  );
  const url = location.origin + "/mcp";
  if (!data) return null;
  return (
    <>
      <Box title={"端末ごとの登録　" + scopeName}>
        <p>
          本人の委任範囲から参照 Tool
          を選択します。外部のクライアントに返す情報も開示に含まれます。推論先の
          API キーとは別に管理してください。
        </p>
        {admin && (
          <Check label="全端末の停止・失効を管理" value={all} on={include} />
        )}
        {!grant ? (
          <small>新規登録には、この範囲で有効な MCP 委任が必要です。</small>
        ) : v ? (
          <>
            <div className="am-grid">
              <Field
                label="端末名"
                required
                value={v.label}
                on={(label) => set({ ...v, label })}
              />
              <Pick
                label="クライアント"
                options={{ Codex: "Codex", Hermes: "Hermes", other: "その他" }}
                value={v.kind}
                on={(kind) => set({ ...v, kind })}
              />
              <Field
                label="端末の有効期限（任意）"
                type="datetime-local"
                value={dateValue(v.expires)}
                on={(d) => set({ ...v, expires: stamp(d) })}
                hint={"委任期限 " + when(grant.expires) + " まで"}
              />
            </div>
            <Multi
              title="許可する Tool"
              options={choices}
              values={v.tools}
              on={(tools) => set({ ...v, tools })}
            />
            <div className="am-actions">
              <Button
                isDisabled={!v.label || !v.tools.length}
                onClick={() =>
                  ask({
                    title: "端末登録の保存",
                    path: "ai/clients",
                    rev: v.revision || 0,
                    impact:
                      v.label +
                      " ・ " +
                      scopeName +
                      " ・ " +
                      v.tools.join("、") +
                      "。無効で保存し、以前の資格は失効します。",
                    body: {
                      id: v.id,
                      project,
                      scope,
                      label: v.label,
                      kind: v.kind,
                      tools: v.tools,
                      expires: v.expires,
                    },
                  })
                }
              >
                保存を確認
              </Button>
              <Button variant="link" onClick={() => set(undefined)}>
                キャンセル
              </Button>
            </div>
          </>
        ) : (
          <Button onClick={() => set({ label: "", kind: "Codex", tools: [] })}>
            端末を登録
          </Button>
        )}
        <details>
          <summary>端末での設定と秘密参照</summary>
          <p>
            登録 → 有効化 →
            資格発行後、利用者の端末で変数に資格を設定します。値は設定ファイルやコマンド履歴に残さず、当該
            HTTPS 宛てにのみ送信します。
          </p>
          <strong>Codex ・ config.toml</strong>
          <pre>
            {'[mcp_servers.alred]\nurl = "' +
              url +
              '"\nbearer_token_env_var = "ALRED_MCP_TOKEN"'}
          </pre>
          <strong>Hermes ・ config.yaml</strong>
          <pre>
            {'mcp_servers:\n  alred:\n    url: "' +
              url +
              '"\n    headers:\n      Authorization: "Bearer ${MCP_ALRED_API_KEY}"'}
          </pre>
          <p>
            Hermes
            は対話登録を優先し、本人専用のプロファイルで変数名を確認します。その他は端末の資格管理から解決した
            Bearer を使用してください。
          </p>
        </details>
      </Box>
      <Entries
        items={data.items.filter(
          (x: Row) => all || (x.scope === scope && x.project === project),
        )}
        render={(row) => <Connection row={row} data={data} edit={set} />}
      />
    </>
  );
}
