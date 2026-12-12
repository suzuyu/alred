import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  Form,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";
type Request = (path: string, body?: object) => Promise<any>;
export function SSHKeyCheck({
  projectId,
  scopeId,
  bastion,
  targets: selectedTargets,
  skipped,
  inspection,
  port,
  workers,
  access,
  administrator,
  request,
  onStart,
  onBusy,
}: {
  projectId: string;
  scopeId: string;
  bastion?: any;
  targets: string[];
  skipped: string[];
  inspection: boolean;
  port: number;
  workers: number;
  access: string;
  administrator: boolean;
  request: Request;
  onStart: () => void;
  onBusy: (busy: boolean) => void;
}) {
  const targets = selectedTargets.filter(host => !skipped.includes(host));
  const [items, setItems] = useState<any[]>([]),
    [previews, setPreviews] = useState<string[]>([]);
  const [busy, setBusy] = useState(false),
    [complete, setComplete] = useState(false),
    [trust, setTrust] = useState(false);
  const [password, setPassword] = useState(""),
    [reason, setReason] = useState(""),
    [error, setError] = useState(""),
    [message, setMessage] = useState("");
  const [filter, setFilter] = useState("all"),
    [page, setPage] = useState(0);
  const [scanning, setScanning] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [replacementTrust, setReplacementTrust] = useState(false);
  const [replacementPassword, setReplacementPassword] = useState("");
  const [replacementReason, setReplacementReason] = useState("");
  const active = useRef(true),
    stop = useRef(false);
  useEffect(
    () => () => {
      active.current = false;
      stop.current = true;
      onBusy(false);
    },
    [],
  );
  function working(value: boolean) {
    setBusy(value);
    onBusy(value);
  }
  async function scan() {
    onStart();
    setScanning(true);
    working(true);
    stop.current = false;
    setItems([]);
    setFilter("all");
    setPage(0);
    setPreviews([]);
    setComplete(false);
    setTrust(false);
    setSelected([]);
    setReplacementTrust(false);
    setReplacementPassword("");
    setPassword("");
    setError("");
    setMessage("");
    let gathered: any[] = [],
      ids: string[] = [];
    try {
      for (let index = 0; index < targets.length; index += 20) {
        if (stop.current || !active.current) break;
        const value = await request(`projects/${projectId}/ssh-keys/scan`, {
          scope_id: scopeId,
          inspection,
          bastion: bastion || null,
          targets: targets.slice(index, index + 20),
          ssh_port: port,
          workers,
          access_mode: access,
        });
        if (!active.current) return;
        if (value.skipped?.length) throw new Error("計画停止の対象が変更されました。正常性確認対象を更新してから再実行してください。");
        gathered = [
          ...gathered,
          ...value.items.map((item: any) => ({ ...item, preview: value.id })),
        ];
        ids = [...ids, value.id];
        setItems(gathered);
        setPreviews(ids);
      }
      if (active.current) {
        setComplete(!stop.current && gathered.length === targets.length);
        if (stop.current)
          setMessage("鍵の確認を中断しました。登録は行っていません。");
      }
    } catch (e) {
      if (active.current) setError((e as Error).message);
    } finally {
      if (active.current) {
        setScanning(false);
        working(false);
      }
    }
  }
  async function enroll() {
    working(true);
    setError("");
    setMessage("");
    try {
      const value = await request(`projects/${projectId}/ssh-keys/enroll`, {
        previews,
        trust_first_seen: trust,
        current_password: password,
        reason,
      });
      if (!active.current) return;
      setMessage(
        `${value.result.registered} 件の鍵を登録しました。「入力と対象を確認」から続行できます。`,
      );
      setItems(
        items.map((item) => ({
          ...item,
          status: item.status === "new" ? "match" : item.status,
        })),
      );
      setTrust(false);
      onStart();
    } catch (e) {
      if (active.current) setError((e as Error).message);
    } finally {
      if (active.current) {
        setPassword("");
        working(false);
      }
    }
  }
  function selectReplacement(names: string[]) {
    setSelected(names);
    setReplacementTrust(false);
    setReplacementPassword("");
  }
  async function replace() {
    working(true);
    setError("");
    setMessage("");
    try {
      const value = await request(`projects/${projectId}/ssh-keys/replace`, {
        selections: items
          .filter((item) => selected.includes(item.hostname))
          .map((item) => ({ preview: item.preview, hostname: item.hostname })),
        trust_replacement: replacementTrust,
        current_password: replacementPassword,
        reason: replacementReason,
      });
      if (!active.current) return;
      setMessage(
        `${value.result.updated} 件の接続先の鍵を更新登録しました。「対象全台の SSH 鍵を確認」を再実行し、「入力と対象を確認」から続行してください。`,
      );
      // Every preview pins the old known_hosts hash, including unselected rows.
      setComplete(false);
      setPreviews([]);
      setSelected([]);
      setReplacementReason("");
      onStart();
    } catch (e) {
      if (active.current) setError((e as Error).message);
    } finally {
      if (active.current) {
        setReplacementTrust(false);
        setReplacementPassword("");
        working(false);
      }
    }
  }
  const labels: Record<string, string> = {
    match: "登録済み・一致",
    new: "未登録（初回信頼が必要）",
    changed: "登録鍵と不一致・停止",
    failed: "取得失敗・停止",
  };
  const newCount = items.filter((item) => item.status === "new").length;
  const changed = items.filter((item) => item.status === "changed");
  const failedCount = items.filter((item) => item.status === "failed").length;
  const blocked = items.some((item) =>
    ["changed", "failed"].includes(item.status),
  );
  const filtered = items.filter(
    (item) => filter === "all" || item.status === filter,
  );
  const visible = filtered.slice(page * 100, (page + 1) * 100);
  const valid =
    projectId &&
    scopeId &&
    targets.length > 0 &&
    targets.length <= 1000 &&
    access === "read" &&
    Number.isInteger(port) &&
    port >= 1 &&
    port <= 65535 &&
    Number.isInteger(workers) &&
    workers >= 1 &&
    workers <= 32;
  return (
    <section className="offline-options" aria-label="SSH ホスト鍵の確認">
      <Title headingLevel="h2">SSH ホスト鍵の確認</Title>
      <p>
        選択した全 {targets.length}{" "}
        台の公開鍵を取得します。機器へのログイン・コマンド実行は行いません。取得だけでは正しい機器の鍵かどうかを証明できません。
      </p>
      {skipped.length > 0 && <Alert isInline variant="info"
        title={targets.length ? `選択 ${selectedTargets.length} 台 ／ 接続対象 ${targets.length} 台 ／ 計画停止 ${skipped.length} 台` : "全対象が計画停止中です。"}>
        取得を省略する機器：{skipped.join("、")}
      </Alert>}
      <Button isDisabled={busy || !valid} onClick={() => void scan()}>
        対象全台の SSH 鍵を確認
      </Button>
      {busy && scanning && (
        <Button
          variant="secondary"
          onClick={() => {
            stop.current = true;
            setMessage("実行中の処理が終わり次第、停止します。");
          }}
        >
          確認を中断
        </Button>
      )}
      <p role="status">
        鍵取得：{items.length} / {targets.length} 台{busy ? "（処理中）" : ""}
      </p>
      {error && <Alert isInline variant="danger" title={error} />}
      {message && <Alert isInline variant="info" title={message} />}
      {!complete && !busy && items.length > 0 && (
        <p>
          一覧は前回の確認結果です。登録・更新するには対象全台の SSH
          鍵を再取得してください。
        </p>
      )}
      {complete && administrator && changed.length > 0 && (
        <Checkbox
          id="ssh-key-select-changed"
          label={`変更鍵を全て選択（全ページ・絞り込み外を含む ${changed.length} 台）`}
          isDisabled={busy}
          isChecked={selected.length === changed.length}
          onChange={(_, checked) =>
            selectReplacement(
              checked ? changed.map((item) => item.hostname) : [],
            )
          }
        />
      )}
      {!!items.length && (
        <FormGroup label="鍵の状態で絞り込み" fieldId="ssh-key-filter">
          <FormSelect
            id="ssh-key-filter"
            value={filter}
            onChange={(_, value) => {
              setFilter(value);
              setPage(0);
            }}
          >
            <FormSelectOption
              value="all"
              label={`全て（${items.length} 台）`}
            />
            {Object.entries(labels).map(([value, label]) => (
              <FormSelectOption
                key={value}
                value={value}
                label={`${label}（${items.filter((item) => item.status === value).length} 台）`}
              />
            ))}
          </FormSelect>
        </FormGroup>
      )}
      {!!items.length && (
        <div className="account-table-scroll">
          <table className="account-table" aria-label="SSH ホスト鍵一覧">
            <thead>
              <tr>
                {administrator && changed.length > 0 && <th>更新対象</th>}
                <th>ホスト名</th>
                <th>接続先 / port</th>
                <th>鍵種別</th>
                <th>SHA256 fingerprint</th>
                <th>状態</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((item) => (
                <tr key={item.hostname}>
                  {administrator && changed.length > 0 && (
                    <td>
                      {item.status === "changed" && (
                        <Checkbox
                          id={`ssh-key-replace-${item.hostname}`}
                          aria-label={`${item.hostname} の鍵を更新対象にする`}
                          isDisabled={busy || !complete}
                          isChecked={selected.includes(item.hostname)}
                          onChange={(_, checked) =>
                            selectReplacement(
                              checked
                                ? [...selected, item.hostname]
                                : selected.filter(
                                    (name) => name !== item.hostname,
                                  ),
                            )
                          }
                        />
                      )}
                    </td>
                  )}
                  <td>{item.hostname}</td>
                  <td>
                    {item.ip}:{item.port}
                  </td>
                  <td>{item.algorithm || "—"}</td>
                  <td style={{ overflowWrap: "anywhere" }}>
                    {item.status === "changed" && "新しい鍵："}
                    {item.fingerprint || "—"}
                    {item.status === "changed" && (
                      <p>登録済み：{item.registered_fingerprints.join(", ")}</p>
                    )}
                  </td>
                  <td>
                    {labels[item.status]}
                    {item.message && <p>{item.message}</p>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {filtered.length > 100 && (
        <div>
          <Button
            variant="secondary"
            isDisabled={page === 0}
            onClick={() => setPage(page - 1)}
          >
            前の 100 台
          </Button>
          <span>
            {" "}
            {page + 1} / {Math.ceil(filtered.length / 100)} ページ{" "}
          </span>
          <Button
            variant="secondary"
            isDisabled={(page + 1) * 100 >= filtered.length}
            onClick={() => setPage(page + 1)}
          >
            次の 100 台
          </Button>
        </div>
      )}
      {blocked && (
        <Alert
          isInline
          variant="danger"
          title="鍵変更または取得失敗があります。初回の一括登録はできません。変更鍵は対象と新しい鍵を確認して更新登録してください。"
        />
      )}
      {failedCount > 0 && (
        <p>
          取得失敗 {failedCount}{" "}
          台は更新できません。接続先・port・疎通を確認して再取得してください。
        </p>
      )}
      {complete &&
        changed.length > 0 &&
        (administrator ? (
          <section aria-label="変更鍵の更新登録">
            <Title headingLevel="h3">変更された鍵を更新登録</Title>
            <p>
              更新対象：{selected.length} / 変更鍵 {changed.length}{" "}
              台。選択した機器だけを更新します。
            </p>
            <Alert
              isInline
              variant="warning"
              title="共有する信頼情報を更新します。"
            >
              同じ接続経路・接続先を使う他の Project にも影響します。 選択した
              IP／port
              の旧鍵は全ての鍵種別を削除し、表示した新しい鍵だけに置き換えます。
              鍵の取得だけでは相手の正当性を証明できません。再作成・機器交換の理由と新しい
              fingerprint を確認してください。
              更新後は収集の入力確認をやり直します。既存の before
              と鍵が異なる場合は新しい before が必要です。
            </Alert>
            <Form onSubmit={(event) => event.preventDefault()}>
              <Checkbox
                id="ssh-key-replacement-trust"
                label="選択した対象・接続先・新しい鍵と共有範囲への影響を確認し、更新登録します"
                isDisabled={busy || selected.length === 0}
                isChecked={replacementTrust}
                onChange={(_, checked) => setReplacementTrust(checked)}
              />
              <FormGroup
                label="更新を承認する WebUI 管理者の現在のパスワード"
                fieldId="ssh-key-replacement-password"
              >
                <TextInput
                  id="ssh-key-replacement-password"
                  type="password"
                  autoComplete="current-password"
                  isDisabled={busy}
                  value={replacementPassword}
                  onChange={(_, value) => setReplacementPassword(value)}
                />
              </FormGroup>
              <FormGroup
                label="鍵更新の理由"
                fieldId="ssh-key-replacement-reason"
              >
                <TextInput
                  id="ssh-key-replacement-reason"
                  isDisabled={busy}
                  value={replacementReason}
                  onChange={(_, value) => setReplacementReason(value)}
                />
              </FormGroup>
              <Button
                isDisabled={
                  busy ||
                  !selected.length ||
                  !replacementTrust ||
                  !replacementPassword ||
                  !replacementReason.trim()
                }
                onClick={() => void replace()}
              >
                選択した変更鍵を更新登録
              </Button>
            </Form>
          </section>
        ) : (
          <p>変更鍵の更新登録はシステム管理者が同じ画面で実施してください。</p>
        ))}
      {complete && !blocked && !newCount && (
        <Alert
          isInline
          variant="success"
          title="全台の登録鍵が一致しています。再承認は不要です。「入力と対象を確認」へ進めます。"
        />
      )}
      {complete && !blocked && newCount > 0 && (
        <>
          <Alert
            isInline
            variant="warning"
            title={`未登録 ${newCount} 台の初回信頼が必要です。`}
          >
            信頼済みの比較元がないため、この操作だけではなりすましを排除できません。対象・接続経路を確認し、初回取得した鍵を信頼する場合に登録してください。以後の鍵変更は拒否します。確認は取得後
            15 分で失効します。
          </Alert>
          {administrator ? (
            <Form onSubmit={(event) => event.preventDefault()}>
              <Checkbox
                id="ssh-key-trust"
                label="対象と接続先を確認し、初回取得した鍵を信頼して登録します"
                isChecked={trust}
                onChange={(_, value) => setTrust(value)}
              />
              <FormGroup
                label="WebUI 管理者の現在のパスワード"
                fieldId="ssh-key-password"
              >
                <TextInput
                  id="ssh-key-password"
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(_, value) => setPassword(value)}
                />
              </FormGroup>
              <FormGroup label="鍵登録の理由" fieldId="ssh-key-reason">
                <TextInput
                  id="ssh-key-reason"
                  value={reason}
                  onChange={(_, value) => setReason(value)}
                />
              </FormGroup>
              <Button
                isDisabled={busy || !trust || !password || !reason.trim()}
                onClick={() => void enroll()}
              >
                未登録鍵を一括登録
              </Button>
            </Form>
          ) : (
            <p>
              共通の信頼情報を変更するため、初回登録はシステム管理者が同じ画面で実施してください。
            </p>
          )}
        </>
      )}
    </section>
  );
}
