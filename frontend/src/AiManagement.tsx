import { TimeChoice, validTime } from "./AiWait";
import { ManualHelp } from "./ManualHelp";
import { responseGuidance, responseSummary, ResponseInfo } from "./AiChat";
import React, { useState, useEffect, useRef } from "react";
import {
  Alert,
  Button,
  Title,
  Modal,
  ModalBody,
  ModalHeader,
  ModalFooter,
} from "@patternfly/react-core";
import {
  Access,
  toolIssue,
  usd,
  Row,
  Action,
  Check,
  Field,
  Manager,
  Props,
  stamp,
  when,
} from "./AiFields";
import { Policy, Registry } from "./AiRegistry";
import { Clients, Delegation } from "./AiClients";
import { History, Reports } from "./AiReports";
import "./ai-management.css";

export function useAiAccess(
  user: string,
  project: string,
  scope: string,
  csrf: string,
  page: string,
  api: Props["request"],
) {
  const [data, set] = useState<{ value: Access; key: string }>();
  const key = JSON.stringify([user, project, scope, csrf]);
  useEffect(() => {
    if (!user) return;
    let live = true;
    const load = () =>
      api("ai/management?" + new URLSearchParams({ project, scope }))
        .then((value) => {
          if (live) set({ value, key });
        })
        .catch(() => {
          if (live) set(undefined);
        });
    load();
    window.addEventListener("alred-ai-change", load);
    return () => {
      live = false;
      window.removeEventListener("alred-ai-change", load);
    };
  }, [key, page]);
  return data?.key === key ? data.value : undefined;
}

const titles: Record<string, string> = {
  "ai-policy": "利用制限・開示",
  "ai-providers": "推論先とモデル",
  "ai-grants": "AI 個別委任",
  "ai-clients": "MCP 接続",
  "ai-usage": "自分の利用状況",
  "ai-audit": "AI 利用履歴",
  "ai-history": "会話履歴",
};
const guidance: Record<string, string> = {
  ...responseGuidance,
  AI_INVALID_CITATION:
    "合成試験の回答に対象外の引用 ID または重複があります。モデルの構造化出力への対応と試験結果を確認してください。",
  AI_STALE:
    "他の変更または期限切れがありました。最新の状態を確認してください。",
  AI_BUSY:
    "利用中です。依存するモデル・会話・委任と同時実行数を確認してください。",
  AI_LIMIT:
    "入力サイズまたは利用枠の上限を超えます。「利用制限・開示」の有料予算と各利用上限、保留額を確認してください。",
  AI_ROUTE_UNVERIFIED: "経路、資格、接続確認、検証記録の順に確認してください。",
  AI_INVALID_INPUT: "入力値と選択条件、期限を確認してください。",
  AI_MODEL_INVALID:
    "モデル能力と文脈長、開示区分、単価の組合せが一致しません。",
  AI_PROVIDER_ERROR:
    "推論先が要求を受け付けませんでした。認証、API 方式、モデルの対応機能を確認してください。",
  AI_PROVIDER_TIMEOUT:
    "通信がタイムアウトしました。推論先の処理が続いている可能性があります。再実行の前に推論先の記録と利用履歴を照合し、タイムアウト設定を確認してください。",
  AI_UNKNOWN_OUTCOME:
    "通信の切断などで結果を確認できません。再実行の前に推論先の記録と利用履歴を確認してください。",
  AI_NARROW_SCOPE: "対象または期間を絞り込んでください。",
  AI_KEY_UNAVAILABLE:
    "API Key の登録・有効期限と、保護領域の鍵・許可リストを確認してください。",
  AI_DUPLICATE: "同じ名称または版が登録済みです。",
};
function errorText(e: any) {
  return [
    e.code,
    guidance[e.code] ||
      e.message ||
      "処理できませんでした。設定と権限を確認してください。",
  ]
    .filter(Boolean)
    .join(" ・ ");
}
function download(data: any) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(
    new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }),
  );
  a.download = "ai-requests.json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
function TestProgress({ limit }: { limit: number }) {
  const [start] = useState(() => performance.now());
  const [elapsed, show] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(
      () => show(Math.floor((performance.now() - start) / 1000)),
      1000,
    );
    return () => window.clearInterval(timer);
  }, [start]);
  return (
    <div>
      <strong role="status">合成試験を実行中</strong>
      <p>
        操作開始から {elapsed} 秒 ・ 推論の上限 {limit} 秒
      </p>
      <small>
        結果を待っています。画面を閉じても送信済みの処理は取り消せません。
      </small>
    </div>
  );
}
function VerificationDigest({
  value,
  on,
  model,
}: {
  value: string;
  on: (digest: string) => void;
  model?: boolean;
}) {
  const generation = useRef(0);
  const [problem, setProblem] = useState("");
  useEffect(() => {
    const invalidate = () => {
      generation.current++;
    };
    document.addEventListener("visibilitychange", invalidate);
    return () => {
      invalidate();
      document.removeEventListener("visibilitychange", invalidate);
    };
  }, []);
  async function read(file: File) {
    const ticket = ++generation.current;
    on("");
    setProblem("");
    if (!file.size || file.size > 1024 * 1024) {
      setProblem(
        "空でない 1 MiB 以下のファイルを選ぶか、SHA-256 を直接入力してください。",
      );
      return;
    }
    try {
      const bytes = await crypto.subtle.digest(
        "SHA-256",
        await file.arrayBuffer(),
      );
      if (ticket === generation.current && !document.hidden)
        on(
          Array.from(new Uint8Array(bytes), (n) =>
            n.toString(16).padStart(2, "0"),
          ).join(""),
        );
    } catch {
      if (ticket === generation.current)
        setProblem(
          "ファイルを読み取れません。SHA-256 を直接入力してください。",
        );
    }
  }
  return (
    <>
      {model !== undefined && (
        <p>
          {model
            ? "対象モデルの ID・版、質問の目的、Tool と応答形式の試験結果"
            : "推論先の経路、認証方式、データの保持・転送条件と確認結果"}
          を日時・確認者とともに記録し、手元で保管してください。API Key
          やパスワードは含めません。
        </p>
      )}
      {window.crypto?.subtle && (
        <div className="am-field">
          <label htmlFor="ai-verification-file">
            検証記録から SHA-256 を計算（任意）
          </label>
          <input
            type="file"
            id="ai-verification-file"
            onChange={(e) => {
              const file = e.currentTarget.files?.[0];
              e.currentTarget.value = "";
              if (file) void read(file);
            }}
          />
          <small>
            1 MiB 以下。ブラウザー内で計算し、ファイル名と内容は送信しません。
          </small>
        </div>
      )}
      {problem && <Alert isInline variant="warning" title={problem} />}
      <Field
        label="検証記録の SHA-256"
        required
        value={value}
        on={(v) => {
          generation.current++;
          setProblem("");
          on(v);
        }}
        hint="直接入力する場合は sha256sum で求めた小文字の英数字 64 桁（0～9、a～f）を指定してください。"
      />
    </>
  );
}

export function AiManagement(props: Props) {
  const { page, admin, request, navigate } = props;
  const [error, report] = useState("");
  const [notice, say] = useState("");
  const [action, select] = useState<Action>();
  const [refresh, update] = useState(0);
  const [opened, reveal] = useState("");
  const [busy, lock] = useState(false);
  const [token, show] = useState("");
  const [password, auth] = useState("");
  const [extra, enter] = useState("");
  const [cloudConfirmed, confirmCloud] = useState(false);
  const [riskAccepted, acceptRisk] = useState(false);
  const [routeConfirmed, confirmRoute] = useState(false);
  const [retentionConfirmed, confirmRetention] = useState(false);
  const [resultConfirmed, confirmResult] = useState(false);
  const [withRecord, includeRecord] = useState(false);
  const [withKey, includeKey] = useState(false);
  const [expiry, setExpiry] = useState("");
  const mounted = useRef(false);
  const submitting = useRef(false);
  const fail = (e: any) => {
    say("");
    report(errorText(e));
  };
  const clear = () => {
    select(undefined);
    auth("");
    enter("");
    includeKey(false);
    confirmRoute(false);
    acceptRisk(false);
    confirmCloud(false);
    confirmRetention(false);
    confirmResult(false);
    includeRecord(false);
    setExpiry("");
    show("");
    report("");
    say("");
  };
  useEffect(() => {
    mounted.current = true;
    const hide = () => {
      if (document.hidden) {
        show("");
        enter("");
        auth("");
      }
    };
    document.addEventListener("visibilitychange", hide);
    return () => {
      mounted.current = false;
      document.removeEventListener("visibilitychange", hide);
    };
  }, []);
  const [testLimit, chooseTime] = useState(0);
  const ask = (v: Action) => {
    const invalid = document.querySelector<HTMLElement>(
      '.ai-management [data-invalid-budget="true"]',
    );
    if (invalid) {
      const details = invalid.closest("details");
      if (details) details.open = true;
      invalid.parentElement?.querySelector("input")?.focus();
      return;
    }
    clear();
    chooseTime(v.testTimeout ?? 0);
    select(v);
  };
  const reload = () => {
    clear();
    update((n) => n + 1);
    window.dispatchEvent(new Event("alred-ai-change"));
  };
  const apply = async () => {
    if (
      !action ||
      submitting.current ||
      (action.testMaximum && !validTime(testLimit, action.testMaximum))
    )
      return;
    submitting.current = true;
    const started = performance.now();
    lock(true);
    report("");
    auth("");
    enter("");
    try {
      const r = await request(
        action.path,
        {
          ...action.body,
          ...(action.testTimeout ? { timeout: testLimit } : {}),
          ...(action.simple ? {} : { current_password: password }),
          ...(action.secret ? { value: extra } : {}),
          ...(action.initialKey && withKey
            ? {
                credential: {
                  value: extra,
                  expires: stamp(expiry),
                  use: action.initialKey,
                },
              }
            : {}),
          ...(action.standardHttp
            ? {
                http_confirmation: {
                  no_internet: routeConfirmed,
                  plaintext_risk: riskAccepted,
                },
              }
            : {}),
          ...(action.cloud ? { cloud_confirmed: cloudConfirmed } : {}),
          ...(action.activation
            ? {
                route_confirmed: routeConfirmed,
                retention_confirmed: retentionConfirmed,
                result_confirmed: resultConfirmed,
                ...(withRecord ? { attachment: extra } : {}),
              }
            : {}),
          ...(action.proof ? { evidence: extra } : {}),
        },
        action.rev,
      );
      if (!mounted.current) return;
      const metering = (r.charges ?? [])
        .map(
          (x: Row) =>
            " 第" +
            x.step +
            "回 " +
            x.tokens.toLocaleString("ja-JP") +
            " tokens ・ " +
            usd(x.cost) +
            " USD（" +
            (x.state === "confirmed" ? "確定" : "保留") +
            "）",
        )
        .join("");
      const elapsed = r.test_id
        ? "（操作時間 " +
          ((performance.now() - started) / 1000).toFixed(1) +
          " 秒 ・ 推論上限 " +
          testLimit +
          " 秒）" +
          (r.responses ?? [])
            .map(
              (v: ResponseInfo) =>
                " 第" + v.step + "回 " + responseSummary(v) + "。",
            )
            .join("")
        : "";
      reload();
      reveal(
        action.path.match(/^ai\/(?:providers|models)\/([^/]+)/)?.[1] ||
          r.id ||
          "",
      );
      if (r.error) {
        const diagnostic = r.test_id && toolIssue(r.tool_issue);
        report(
          (diagnostic
            ? r.error + " ・ " + diagnostic
            : errorText({
                code: r.error,
                message: r.test_id
                  ? "合成試験に失敗しました。利用履歴とモデルの設定を確認してください。"
                  : "接続確認に失敗しました。設定・証明書・資格を確認してください。",
              })) +
            elapsed +
            metering,
        );
        return;
      }
      if (r.token && !document.hidden) show(r.token);
      if (r.export) download(r.export);
      say(
        action.title +
          (action.activation ? "しました。" : "が完了しました。") +
          elapsed +
          metering +
          (r.test_id
            ? " 推論 " +
              r.calls +
              " 回 ・ " +
              (r.tools ? "Tool 往復成功 ・ " : "") +
              (r.structured ? "JSON Schema 指定 ・ " : "") +
              "JSON と引用を確認しました。" +
              (action.nextStep ?? "有効化は別操作です。")
            : "") +
          (action.activation
            ? action.cloud
              ? " 検証記録を保存しました。Cloud の自由質問・資料相談は Project 全体の「AI 個別委任」でモデル別に許可し、有効期限を指定してください。"
              : action.standardHttp
                ? " 通常利用の個別委任が必要です。「IAM と管理」→「AI 個別委任」でモデルと範囲を再確認してください。"
                : " 検証記録を保存しました。「IAM と管理」→「AI 個別委任」で利用者と範囲を確認してください。"
            : "") +
          (r.candidates
            ? " 候補 " +
              r.candidates.length +
              " 件" +
              (r.truncated ? "（一部のみ）" : "") +
              "。「モデルを追加」から選択してください。"
            : "") +
          (r.secret_ref ? " API Key 管理 ID " + r.secret_ref : "") +
          (r.expires ? " 期限 " + when(r.expires) : ""),
      );
    } catch (e) {
      fail(e);
    } finally {
      lock(false);
      submitting.current = false;
    }
  };
  const [filter] = useState(() => (page === "ai-audit" ? pendingProvider : ""));
  useEffect(() => {
    pendingProvider = "";
  }, []);
  const usage = (id: string) => {
    pendingProvider = id;
    navigate("ai-audit");
  };
  return (
    <Manager.Provider
      value={{ ...props, refresh, ask, clear, fail, usage, filter, opened }}
    >
      <div className="ai-management am-stack">
        <div className="am-header">
          <Title headingLevel="h1" size="2xl">
            {titles[page]}
          </Title>
          {page === "ai-providers" && (
            <ManualHelp
              api={props.request}
              topic="provider-overview"
              label="この画面のヘルプ"
            />
          )}
          <Button variant="secondary" onClick={reload} isDisabled={busy}>
            再読み込み
          </Button>
        </div>
        {notice && <Alert variant="success" title={notice} isInline />}
        {error && !action && <Alert variant="danger" title={error} isInline />}
        <div className="am-stack" key={refresh}>
          {page === "ai-policy" && admin && <Policy />}
          {page === "ai-providers" && admin && <Registry />}
          {page === "ai-clients" && <Clients />}
          {page === "ai-grants" && props.project && <Delegation />}
          {page === "ai-history" && <History />}
          {(page === "ai-usage" || (page === "ai-audit" && admin)) && (
            <Reports audit={page === "ai-audit"} />
          )}
        </div>
        {action && (
          <Modal
            isOpen
            variant="small"
            aria-label="変更の確認"
            onClose={() => {
              if (!busy) clear();
            }}
          >
            <ModalHeader title={action.title} />
            <ModalBody>
              <div className="ai-management am-stack">
                <p>{action.impact}</p>
                {action.standardHttp && !busy && (
                  <>
                    <Alert
                      variant="warning"
                      isInline
                      title="HTTP は通信を暗号化しません。"
                    >
                      API
                      Key、質問、保存判定、回答が盗み見られたり、改ざんされたりするおそれがあります。IP
                      だけでは閉域を確認できません。経路が不明な場合は HTTPS
                      を使用してください。
                    </Alert>
                    <Check
                      label="最終推論先まで、予備経路や VPN の下位回線を含めインターネットを経由せず、外部転送もないことを確認しました"
                      value={routeConfirmed}
                      on={confirmRoute}
                    />
                    <Check
                      label="平文通信での盗聴・改ざん・なりすまし・鍵漏えいのリスクを理解し、この宛先で通常利用を許可します"
                      value={riskAccepted}
                      on={acceptRisk}
                    />
                  </>
                )}
                {action.testMaximum && !busy && (
                  <TimeChoice
                    value={testLimit}
                    maximum={action.testMaximum}
                    on={chooseTime}
                  />
                )}
                {action.cloud && action.testTimeout && !busy && (
                  <>
                    <Alert
                      isInline
                      variant="warning"
                      title="Cloud に合成データを送信し、実際に課金される場合があります。"
                    >
                      登録単価に基づく予約額です。契約上の追加費用は含みません。機器情報・履歴は添付しません。送信後は取り消せません。
                    </Alert>
                    <Check
                      label="送信先・保持条件と最大予約額を確認し、外部送信と費用に同意します"
                      value={cloudConfirmed}
                      on={confirmCloud}
                    />
                  </>
                )}
                {busy && action.testTimeout && (
                  <TestProgress limit={testLimit} />
                )}
                {action.initialKey && !busy && (
                  <>
                    <Check
                      label="API Key も登録する"
                      value={withKey}
                      on={(enabled) => {
                        includeKey(enabled);
                        enter("");
                        setExpiry("");
                      }}
                    />
                    {withKey && (
                      <Field
                        label="API Key の有効期限"
                        type="datetime-local"
                        value={expiry}
                        on={setExpiry}
                        required
                      />
                    )}
                  </>
                )}
                {!busy && (action.secret || (action.initialKey && withKey)) && (
                  <Field
                    label="API Key"
                    type="password"
                    required
                    value={extra}
                    on={enter}
                    hint="専用キーの値だけを入力します。Bearer は不要です。保存後は再表示できません。"
                  />
                )}
                {action.activation && !busy && (
                  <>
                    <dl>
                      {action.activation.map(([key, text]) => (
                        <React.Fragment key={key}>
                          <dt>
                            <strong>{key}</strong>
                          </dt>
                          <dd>{text}</dd>
                        </React.Fragment>
                      ))}
                    </dl>
                    {!action.standardHttp && (
                      <Check
                        label={
                          action.cloud
                            ? "外部送信先・中継経路と転送条件を確認しました"
                            : "実際の推論先まで閉域の固定経路で、外部転送がないことを確認しました"
                        }
                        value={routeConfirmed}
                        on={confirmRoute}
                      />
                    )}
                    <Check
                      label="ログを含むデータの保持条件を確認しました"
                      value={retentionConfirmed}
                      on={confirmRetention}
                    />
                    <Check
                      label="対象モデルの版・質問の目的と合成試験の結果を確認しました"
                      value={resultConfirmed}
                      on={confirmResult}
                    />
                    {action.cloud && (
                      <Check
                        label="Cloud の課金条件・予算と許可する質問の範囲を確認しました"
                        value={cloudConfirmed}
                        on={confirmCloud}
                      />
                    )}
                    <small>
                      alred が検証記録を作成し、SHA-256
                      を自動計算します。ファイルの用意は不要です。
                    </small>
                    <Check
                      label="補足の検証記録を追加する（任意）"
                      value={withRecord}
                      on={(checked) => {
                        enter("");
                        includeRecord(checked);
                      }}
                    />
                    {withRecord && (
                      <VerificationDigest value={extra} on={enter} />
                    )}
                  </>
                )}
                {action.proof &&
                  !busy &&
                  (action.proof !== true ? (
                    <VerificationDigest
                      value={extra}
                      on={enter}
                      model={action.proof === "model"}
                    />
                  ) : (
                    <Field
                      label="検証記録の SHA-256"
                      required
                      value={extra}
                      on={enter}
                      hint="発行元の記録と照合した証跡の小文字 64 桁。"
                    />
                  ))}
                {!action.simple && !busy && (
                  <Field
                    label="現在のパスワード"
                    type="password"
                    required
                    value={password}
                    on={auth}
                    hint="本人確認後にログインセッションを更新します。未保存の一時会話は終了します。"
                  />
                )}
                {error && <Alert variant="danger" title={error} isInline />}
              </div>
            </ModalBody>
            <ModalFooter>
              <Button
                variant={action.danger ? "danger" : "primary"}
                isLoading={busy}
                isDisabled={
                  busy ||
                  (!action.simple && !password) ||
                  (action.secret && !extra) ||
                  (!!action.initialKey &&
                    withKey &&
                    (!extra ||
                      !stamp(expiry) ||
                      Number(stamp(expiry)) <= Date.now() / 1000)) ||
                  (!!action.standardHttp &&
                    (!routeConfirmed || !riskAccepted)) ||
                  (!!action.cloud && !cloudConfirmed) ||
                  (!!action.activation &&
                    (!routeConfirmed ||
                      !retentionConfirmed ||
                      !resultConfirmed)) ||
                  ((action.proof || withRecord) &&
                    !/^[a-f0-9]{64}$/.test(extra))
                }
                onClick={apply}
              >
                確認して実行
              </Button>
              <Button variant="link" isDisabled={busy} onClick={clear}>
                キャンセル
              </Button>
            </ModalFooter>
          </Modal>
        )}
        {token && (
          <Modal
            isOpen
            variant="small"
            aria-label="資格の受け取り"
            onClose={clear}
          >
            <ModalHeader title="一度だけ表示される資格" />
            <ModalBody>
              端末の保護された資格ストアへ保存してください。閉じた後は再発行が必要です。
              <p>
                <code style={{ overflowWrap: "anywhere" }}>{token}</code>
              </p>
            </ModalBody>
            <ModalFooter>
              <Button onClick={clear}>表示を閉じる</Button>
            </ModalFooter>
          </Modal>
        )}
      </div>
    </Manager.Provider>
  );
}
let pendingProvider = "";
