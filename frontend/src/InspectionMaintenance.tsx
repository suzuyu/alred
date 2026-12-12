import React, { useState } from "react";
import { Alert, Button } from "@patternfly/react-core";
import { topologyTime } from "./topologyTime";

type RecordRow = {
  id: string;
  host: string;
  start: string;
  end: string | null;
  reason: string;
  actor: string;
  generation: string;
  ended_at?: string;
  peer_count: number;
  blocked_work?: string[];
};
export function InspectionMaintenance({
  project,
  generation,
  hosts,
  get,
  change,
}: {
  project: string;
  generation: string;
  hosts: string[];
  get: (path: string) => Promise<any>;
  change: (path: string, body: object) => Promise<any>;
}) {
  const path =
    "projects/" + encodeURIComponent(project) + "/inspection-maintenance";
  const [rows, setRows] = useState<RecordRow[]>([]),
    [host, setHost] = useState("");
  const [start, setStart] = useState(() =>
      topologyTime(new Date().toISOString()).slice(0, 16),
    ),
    [end, setEnd] = useState("");
  const [reason, setReason] = useState(""),
    [password, setPassword] = useState("");
  const [closing, setClosing] = useState(""),
    [busy, setBusy] = useState(false);
  const [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  const [restricted, setRestricted] = useState(false);
  const [overlay, setOverlay] = useState(false);
  const workName = "Fabric Overlay 変更（L2VNI／L3VNI の追加・変更・削除）";
  const reload = async () => {
    setRows((await get(path)).items);
  };
  const save = async () => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const auth = { current_password: password, reason };
      if (closing) await change(path + "/" + closing + "/end", auth);
      else
        await change(path, {
          ...auth,
          generation,
          blocked_work: restricted && overlay ? ["fabric_overlay"] : [],
          host,
          start: start + ":00+09:00",
          end: end ? end + ":00+09:00" : null,
        });
      setNotice(
        closing ? "計画停止を終了しました。" : "計画停止を登録しました。",
      );
      setClosing("");
      setRestricted(false);
      setOverlay(false);
      setReason("");
      await reload();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPassword("");
      setBusy(false);
    }
  };
  return (
    <details
      onToggle={(event) => {
        if (event.currentTarget.open)
          reload().catch((e) => setError(e.message));
      }}
    >
      <summary>計画停止（通常の収集・正常性確認）</summary>
      <p>
        期間内の通常点検では停止機器の収集を省略します。両端の Config
        から確認できた BGP 隣接は結果に計画停止として表示します。
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {notice && <Alert isInline variant="success" title={notice} />}
      {rows.length > 0 && (
        <div style={{ overflowX: "auto" }}>
          <table className="alred-data-table">
            <thead>
              <tr>
                {[
                  "機器",
                  "開始／終了（JST）",
                  "理由",
                  "登録者",
                  "対象の隣接数",
                  "変更作業の制限",
                  "状態",
                ].map((h) => (
                  <th key={h}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id}>
                  <td>{r.host}</td>
                  <td>
                    {topologyTime(r.start)}
                    <br />
                    {r.ended_at || r.end
                      ? topologyTime(r.ended_at || r.end)
                      : "終了未定"}
                  </td>
                  <td>{r.reason}</td>
                  <td>{r.actor}</td>
                  <td>{r.peer_count} 件</td>
                  <td>
                    {r.blocked_work?.includes("fabric_overlay")
                      ? workName + " の計画・承認も禁止"
                      : "標準（投入保留）"}
                  </td>
                  <td>
                    {r.ended_at ||
                    (r.end !== null && Date.parse(r.end) <= Date.now()) ? (
                      "終了済み"
                    ) : (
                      <>
                        {r.generation !== generation
                          ? "台帳更新・再登録が必要"
                          : Date.parse(r.start) > Date.now()
                            ? "予定"
                            : "停止中"}{" "}
                        <Button
                          variant="link"
                          onClick={() => {
                            setClosing(r.id);
                            setReason("");
                            setPassword("");
                          }}
                        >
                          終了手続き
                        </Button>
                      </>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div style={{ display: "grid", gap: 8, maxWidth: "38rem" }}>
        {closing ? (
          <strong>
            {rows.find((r) => r.id === closing)?.host} の計画停止を終了
          </strong>
        ) : (
          <>
            <label>
              停止する機器{" "}
              <select value={host} onChange={(e) => setHost(e.target.value)}>
                <option value="">選択してください</option>
                {hosts.map((h) => (
                  <option key={h}>{h}</option>
                ))}
              </select>
            </label>
            <label>
              開始（JST）{" "}
              <input
                type="datetime-local"
                value={start}
                onChange={(e) => setStart(e.target.value)}
              />
            </label>
            <label>
              終了（JST・任意）{" "}
              <input
                type="datetime-local"
                value={end}
                onChange={(e) => setEnd(e.target.value)}
              />
            </label>
            <small>
              終了日時が未定の場合は空欄にしてください。復旧時に「終了手続き」で通常点検を再開できます。
            </small>
            <fieldset>
              <legend>この機器を含む変更作業</legend>
              <p>
                保存済み Config で vPC
                ペアが確認できる場合は、相方を対象とする作業にも同じ制限がかかります。
              </p>
              <label>
                <input
                  type="radio"
                  name="maintenance-policy"
                  checked={!restricted}
                  aria-describedby="maintenance-standard-help"
                  onChange={() => setRestricted(false)}
                />{" "}
                標準（既定）
              </label>
              <p id="maintenance-standard-help">
                保存済み Config
                で準備計画を作成し、事前承認できます。投入は復旧後に Before
                を再取得して確認するまで保留します。
              </p>
              <label>
                <input
                  type="radio"
                  name="maintenance-policy"
                  checked={restricted}
                  aria-describedby="maintenance-strict-help"
                  onChange={() => setRestricted(true)}
                />{" "}
                指定した作業の計画・承認も禁止
              </label>
              <p id="maintenance-strict-help">
                停止期間中は指定作業の新規計画、承認申請、承認、投入開始を禁止します。既存計画の参照・取り下げはできます。
              </p>
              {restricted && (
                <fieldset>
                  <legend>禁止する作業（必須）</legend>
                  <label>
                    <input
                      type="checkbox"
                      checked={overlay}
                      onChange={(e) => setOverlay(e.target.checked)}
                    />{" "}
                    {workName}
                  </label>
                </fieldset>
              )}
            </fieldset>
          </>
        )}
        <label>
          {closing ? "終了理由" : "停止理由"}{" "}
          <input
            maxLength={500}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
        </label>
        <label>
          本人確認パスワード{" "}
          <input
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        {!closing && host && (
          <p aria-live="polite">
            {host} の停止期間は {start}（JST）から{" "}
            {end ? end + "（JST）まで" : "終了未定"}です。
            {restricted
              ? overlay
                ? workName + " の計画・承認・投入開始を禁止します。"
                : "禁止する作業を選んでください。"
              : "準備計画・事前承認は可能です。投入は復旧後の Before 確認まで保留します。"}
          </p>
        )}
        <div>
          <Button
            isDisabled={
              busy ||
              !reason.trim() ||
              !password ||
              (!closing &&
                ((restricted && !overlay) ||
                  !hosts.includes(host) ||
                  !start ||
                  (end !== "" && end <= start)))
            }
            onClick={save}
          >
            {closing ? "停止期間を終了" : "計画停止を登録"}
          </Button>
          {closing && (
            <Button
              variant="link"
              onClick={() => {
                setClosing("");
                setPassword("");
              }}
            >
              キャンセル
            </Button>
          )}
        </div>
      </div>
    </details>
  );
}
