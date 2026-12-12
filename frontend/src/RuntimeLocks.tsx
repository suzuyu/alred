import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Title,
  TextInput,
  Checkbox,
} from "@patternfly/react-core";
export function RuntimeLocks({
  get,
  change,
}: {
  get: (path: string) => Promise<any>;
  change: (body: object) => Promise<any>;
}) {
  const [data, setData] = useState<any>(null),
    [selected, setSelected] = useState<any>(null),
    [error, setError] = useState(""),
    [notice, setNotice] = useState(""),
    [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(""),
    [reason, setReason] = useState(""),
    [password, setPassword] = useState("");
  const [checked, setChecked] = useState<string[]>([]);
  async function load() {
    setBusy(true);
    setSelected(null);
    setChecked([]);
    setPassword("");
    setError("");
    try {
      setData(await get("admin/runtime-locks"));
    } catch (e) {
      setData(null);
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    void load();
  }, []);
  async function recover() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await change(
        selected.items
          ? {
              action: selected.action,
              items: selected.items.map((item: any) => ({
                resource: item.resource,
                confirmation: item.confirmation,
              })),
              confirm_count: Number(confirm),
              reason,
              current_password: password,
            }
          : {
              action: selected.lock ? "release" : "resolve",
              resource: selected.resource,
              confirmation: selected.confirmation,
              confirm_resource: confirm,
              reason,
              current_password: password,
            },
      );
      setNotice(
        (selected.items ? selected.action === "release" : selected.lock)
          ? "手順 1/2：残留ロックを隔離しました。まだ実行できません。続けて対象行の「復旧確認」で状態を確認し、保留を解除してください。"
          : "手順 2/2：復旧確認待ちを解除しました。再実行できます。他の対象機器にも保留がある場合は個別に確認してください。",
      );
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPassword("");
      setBusy(false);
    }
  }
  return (
    <Card>
      <CardBody>
        <Title headingLevel="h1">実行・ロック管理</Title>
        <p>
          残留ロックを診断します。解除後も復旧確認待ちを保持し、状態を確認した後に再開します。稼働中・停止確認不能のロックは解除できません。
        </p>
        <Button
          variant="secondary"
          onClick={() => void load()}
          isDisabled={busy}
        >
          ロックを再診断
        </Button>
        {error && <Alert isInline variant="danger" title={error} />}
        {notice && <Alert isInline variant="success" title={notice} />}
        {data && (
          <>
            <p>
              共通 lock root:{" "}
              <code style={{ overflowWrap: "anywhere" }}>{data.root}</code>
            </p>
            {data.invalid_files.length > 0 && (
              <Alert
                isInline
                variant="danger"
                title="不完全なロック記録があります。OS 管理者によるオフライン確認が必要です。"
              />
            )}
            {!!data.reservations?.length && (
              <section aria-label="変更予約の状態">
                <Title headingLevel="h2">変更予約</Title>
                <p>
                  期限切れや返却後も、実行中・復旧待ちの機器がある予約は安全保持を継続します。
                </p>
                <div className="account-table-scroll">
                  <table className="account-table" aria-label="変更予約">
                    <thead>
                      <tr>
                        <th>所有者</th>
                        <th>対象台数</th>
                        <th>排他範囲</th>
                        <th>期限</th>
                        <th>状態</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.reservations.map((r: any) => (
                        <tr key={r.id}>
                          <td>{r.owner_label || r.owner}</td>
                          <td>{r.resources.length}</td>
                          <td>
                            {r.mode === "all" ? "全機器アクセス" : "変更・保存"}
                          </td>
                          <td>
                            {new Date(
                              Math.min(r.expires_at, r.last_activity + 600) *
                                1000,
                            ).toLocaleString()}
                          </td>
                          <td>
                            {r.active
                              ? "取得済み"
                              : r.busy
                                ? "失効・安全保持中"
                                : r.released
                                  ? "返却済み"
                                  : "期限切れ"}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            )}
            <div className="account-table-scroll">
              <Button
                variant="link"
                isDisabled={busy}
                onClick={() => {
                  setChecked(
                    data.items
                      .filter(
                        (item: any) => item.lock && item.owner_alive === false,
                      )
                      .map((item: any) => item.resource),
                  );
                  setSelected(null);
                }}
              >
                停止確認済みをすべて選択
              </Button>
              <Button
                variant="link"
                isDisabled={busy}
                onClick={() => {
                  setChecked(
                    data.items
                      .filter((item: any) => !item.lock && item.hold)
                      .map((item: any) => item.resource),
                  );
                  setSelected(null);
                }}
              >
                復旧確認待ちをすべて選択
              </Button>
              {(["release", "resolve"] as const).map((action) => (
                <Button
                  key={action}
                  variant="secondary"
                  isDisabled={busy || !checked.length}
                  onClick={() => {
                    const items = data.items.filter((item: any) =>
                      checked.includes(item.resource),
                    );
                    if (
                      items.some((item: any) =>
                        action === "release"
                          ? !item.lock || item.owner_alive !== false
                          : item.lock || !item.hold,
                      )
                    ) {
                      setError(
                        "隔離するロックと復旧確認待ちは分けて選択してください。",
                      );
                      return;
                    }
                    setSelected({
                      items,
                      action,
                      resource: `${items.length} 件の資源`,
                    });
                    setConfirm("");
                    setReason("");
                    setPassword("");
                    setError("");
                  }}
                >
                  {action === "release"
                    ? "選択した残留ロックを一括隔離"
                    : "選択した保留を一括復旧確認"}
                </Button>
              ))}
              <table className="account-table" aria-label="共通ロック">
                <thead>
                  <tr>
                    <th>資源</th>
                    <th>選択</th>
                    <th>所有 process</th>
                    <th>状態</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((item: any) => (
                    <tr key={item.resource}>
                      <td>{item.resource}</td>
                      <td>
                        <Checkbox
                          id={`select-lock-${item.resource}`}
                          aria-label={`${item.resource} を選択`}
                          isDisabled={
                            busy || (item.lock && item.owner_alive !== false)
                          }
                          isChecked={checked.includes(item.resource)}
                          onChange={(_, selected) => {
                            setChecked(
                              selected
                                ? [...checked, item.resource]
                                : checked.filter((r) => r !== item.resource),
                            );
                            setSelected(null);
                          }}
                        />
                      </td>
                      <td>{item.lock?.document.owner?.pid ?? "—"}</td>
                      <td>
                        {item.hold
                          ? "復旧確認待ち"
                          : item.owner_alive === true
                            ? "稼働中"
                            : item.owner_alive === false
                              ? "停止確認済み"
                              : "確認不能"}
                      </td>
                      <td>
                        <Button
                          variant="link"
                          isDisabled={
                            busy || (item.lock && item.owner_alive !== false)
                          }
                          onClick={() => {
                            setSelected(item);
                            setConfirm("");
                            setReason("");
                            setPassword("");
                          }}
                        >
                          {item.lock ? "残留ロックを解除" : "復旧確認"}
                        </Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {data.items.length === 0 && <p>現在の共通ロックはありません。</p>}
          </>
        )}
        {selected && (
          <section aria-label="ロック復旧確認">
            <Title headingLevel="h2">{selected.resource}</Title>
            <p>
              {(selected.items ? selected.action === "release" : selected.lock)
                ? "元の記録を保全して解除します。解除だけでは通常実行を再開できません。"
                : "対象の停止と成果物・機器状態を確認した上で保留を解除してください。job を成功扱いにはしません。"}
            </p>
            {selected.items && (
              <ul>
                {selected.items.map((item: any) => (
                  <li key={item.resource}>{item.resource}</li>
                ))}
              </ul>
            )}
            <label htmlFor="lock-confirm">
              {selected.items
                ? "一覧を確認し対象件数を入力"
                : "対象資源を再入力"}
            </label>
            <TextInput
              id="lock-confirm"
              value={confirm}
              onChange={(_, v) => setConfirm(v)}
            />
            <label htmlFor="lock-reason">停止・状態確認の記録と理由</label>
            <TextInput
              id="lock-reason"
              value={reason}
              onChange={(_, v) => setReason(v)}
              maxLength={500}
            />
            <label htmlFor="lock-password">自分の現在のパスワード</label>
            <TextInput
              id="lock-password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(_, v) => setPassword(v)}
            />
            <Button
              variant="danger"
              isDisabled={
                busy ||
                (selected.items
                  ? confirm !== String(selected.items.length)
                  : confirm !== selected.resource) ||
                !reason.trim() ||
                !password
              }
              onClick={() => void recover()}
            >
              再認証して復旧操作を実行
            </Button>
          </section>
        )}
      </CardBody>
    </Card>
  );
}
