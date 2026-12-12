import React, { useEffect, useState } from "react";
import { Alert, Button, TextArea, Title } from "@patternfly/react-core";

export function CollectionCommands({ project, input, request, extra, onExtra, disabled }: {
  project: string; input: any; request: (path: string, body?: object) => Promise<any>;
  extra: string; onExtra: (value: string) => void; disabled: boolean;
}) {
  const [reply, setReply] = useState<any>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const signature = JSON.stringify(input);
  useEffect(() => { setReply(null); setError(""); }, [project, signature]);
  const latest = React.useRef("");
  latest.current = project + signature;
  async function load() {
    const ticket = latest.current;
    setBusy(true); setError("");
    try {
      const value = await request(`projects/${project}/collection-commands`, input);
      if (ticket === latest.current) setReply(value);
    } catch (e: any) { if (ticket === latest.current) setError(e.message); }
    finally { setBusy(false); }
  }
  return <section aria-label="取得コマンド" className="offline-options">
    <Title headingLevel="h3">取得コマンド</Title>
    <p>profile と function に応じたコマンドを機器ごとに統合します。自動追加された観測機器も含みます。一覧の確認では機器に接続しません。</p>
    <label htmlFor="collection-extra-commands">追加 show コマンド（一行に一つ）</label>
    <TextArea id="collection-extra-commands" value={extra} isDisabled={disabled}
      onChange={(_, value) => onExtra(value)} rows={3} />
    <p>全機器に追加する例は <code>show interface transceiver</code>、公開 role が leaf の NX-OS 機器に追加する例は <code>[nxos:leaf] show forwarding ipv6 route vrf all</code> です。最大 50 件で、結果は raw に保存します。対応 parser があるコマンドは解析も行います。After・切り戻しでは Before の指定を継承します。</p>
    <Button variant="secondary" onClick={() => void load()} isDisabled={busy || !input.targets.length || !input.profiles.length}>統合済み取得コマンドを表示</Button>
    {error && <Alert isInline variant="danger" title={error} />}
    {reply?.legacy && <Alert isInline variant="warning" title="旧形式の roles 定義では function による取得制限を行いません。roles schema v2 の function 定義を確認してください。" />}
    {reply && <p>{reply.items.length} 台 / 追加 {reply.extra_show_commands.length} コマンド</p>}
    {reply?.items.map((item: any) => <details key={item.hostname}>
      <summary>{item.hostname} / {item.functions.join(", ") || "Overlay function なし"} / {item.commands.length} コマンド</summary>
      <pre>{item.commands.join("\n")}</pre>
    </details>)}
  </section>;
}
