import React, { useEffect, useState } from "react";
import { Alert, Button, Label, Title } from "@patternfly/react-core";
import { currentPreparation, preparationTitle } from "./ClabProbe";

export function observation(item: any) {
  const latest = item.latest;
  if (
    !item.server.enabled ||
    latest?.revision !== item.server.revision ||
    !item.environment_confirmed ||
    latest?.state !== "CONFIRMED"
  )
    return;
  return latest.result;
}

function time(value?: string) {
  return value && Number.isFinite(Date.parse(value))
    ? new Date(value).toLocaleString("ja-JP")
    : "日時未取得";
}

export function Status({ item, step }: { item: any; step: string }) {
  const prep = currentPreparation(item);
  const server = item.server;
  const old = item.latest && item.latest.revision !== server.revision;
  const pending = !old && item.latest?.state === "RUNNING";
  const title = preparationTitle(
    step && !old && server.enabled ? step : prep,
    server.transport === "ssh",
    server.operator_setup?.username,
  );
  const status = !server.enabled
    ? "利用停止中"
    : pending
      ? "診断中"
      : old || (item.latest && prep === "pending")
        ? "再診断が必要"
        : prep === "pending"
          ? "未診断"
          : item.usage_error || prep !== "ready"
            ? "要確認"
            : "準備済み";
  return (
    <>
      <Label
        color={
          status === "準備済み"
            ? "green"
            : status === "要確認" || status === "再診断が必要"
              ? "orange"
              : "grey"
        }
      >
        {status}
      </Label>
      {server.enabled && !pending && (
        <div>
          {(step && !old) || !["未診断", "再診断が必要"].includes(status)
            ? title
            : "「詳細・動作試験」で確認"}
        </div>
      )}
      {!old && !pending && item.latest?.result?.completed_at && (
        <small>{time(item.latest.result.completed_at)}</small>
      )}
    </>
  );
}

const gib = (v?: number) =>
  Number.isFinite(v) ? (v! / 2 ** 30).toFixed(1) + " GiB" : "未確認";
type Props = {
  item: any;
  get: (path: string) => Promise<any>;
  diagnose: () => void;
  network: () => void;
  images: () => void;
  disabled: boolean;
};

export function ServerStatus({
  item,
  get,
  diagnose,
  network,
  images,
  disabled,
}: Props) {
  const id = item.server.id;
  const snapshot = observation(item);
  const cap = snapshot?.capacity;
  const tags = snapshot?.image_inventory_complete ? snapshot.images : null;
  const [net, setNet] = useState<any>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    get("admin/clab-networks?server=" + encodeURIComponent(id))
      .then((value) => {
        if (active) setNet(value);
      })
      .catch(() => {
        if (active) setFailed(true);
      });
    return () => {
      active = false;
    };
  }, [id]);
  const confirmed =
    snapshot &&
    net?.confirmed &&
    net.revision === item.server.revision &&
    net.probe_id === item.latest.id;
  const gateways = new Set(
    (confirmed ? (net.discovery?.candidates ?? []) : [])
      .filter((c: any) => c.gateway)
      .map((c: any) => c.bridge),
  );
  const rows = net?.profiles ?? [];
  const observed = (item.labs ?? []).filter((lab: any) => lab.observation);
  const resources = [
    [
      "CPU の空き目安",
      cap?.available_cpu == null ? "未確認" : cap.available_cpu + " vCPU",
      cap?.cpu == null ? "総数未確認" : "全 " + cap.cpu + " vCPU",
    ],
    [
      "メモリの空き",
      gib(cap?.available_mib == null ? undefined : cap.available_mib * 2 ** 20),
      cap?.memory_mib == null
        ? "総容量未確認"
        : "全 " + gib(cap.memory_mib * 2 ** 20),
    ],
    ["作業先の空き", gib(cap?.workspace_free_bytes), item.server.runtime_root],
    ["Docker 領域の空き", gib(cap?.docker_free_bytes), "Image・コンテナ用"],
  ];
  return (
    <>
      <div>
        <Title headingLevel="h3">保存済みの診断結果</Title>
        <p>
          {snapshot
            ? snapshot.completed_at
              ? time(snapshot.completed_at) + " 時点。"
              : "前回の診断日時は未取得です。"
            : "有効な診断結果がありません。"}
          ラボの起動条件は転送後に確認します。
        </p>
      </div>
      <dl className="clab-capacity">
        {resources.map(([label, value, hint]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>
              <strong>{value}</strong>
              <small>{hint}</small>
            </dd>
          </div>
        ))}
      </dl>
      <small>
        CPU は論理 CPU 数と直近 1 分の負荷から算出します。作業先と Docker
        が同じディスクを使う場合があります。
      </small>
      <p>
        Docker　{snapshot?.docker_server_version || "未確認"}
        　／　Containerlab　{snapshot?.containerlab_version || "未確認"}
      </p>
      {tags ? (
        <details>
          <summary>導入済み Image（{tags.length} 件）</summary>
          <ul>
            {tags.map((v: any, i: number) => (
              <li key={i}>
                {v.repository}:{v.tag}
              </li>
            ))}
          </ul>
          {!tags.length && <p>タグ付き Image がありません。</p>}
        </details>
      ) : (
        <p>導入済み Image　未確認</p>
      )}
      <Title headingLevel="h3">管理ネットワーク</Title>
      <p>既定は隔離です。外部接続はラボごとに選択します。</p>
      {failed ? (
        <Alert
          isInline
          variant="warning"
          title="管理網の記録を取得できません。記録を再読込してください。"
        />
      ) : !net ? (
        <p role="status">管理網を確認中…</p>
      ) : !rows.length ? (
        <p>外部管理網は未登録です。</p>
      ) : (
        <ul>
          {rows.map((p: any) => (
            <li key={p.network}>
              <b>{p.network}</b>（{p.bridge} ／ {p.subnet}）{"　"}
              {confirmed && p.free_confirmed ? (
                <>
                  固定 IP の空き {p.free} 件{"　"}
                  {p.bound_id === "auto"
                    ? "初回起動時に共有網を作成し、撤去後も維持します。"
                    : "既存の共有網を再利用"}
                </>
              ) : (
                "固定 IP の空き・共有網は未確認です。再診断してください。"
              )}
            </li>
          ))}
        </ul>
      )}
      {gateways.size > 0 && (
        <Alert
          isInline
          variant="warning"
          title="管理回線と共用している可能性があります"
        >
          {Array.from(gateways).join("、")} に既定経路があります。外部接続の前に
          SSH への影響を確認してください。
        </Alert>
      )}
      <div className="clab-status-actions">
        <Button
          variant="secondary"
          isDisabled={disabled || !item.server.enabled}
          onClick={diagnose}
        >
          詳細・動作試験を開く
        </Button>
        <Button variant="secondary" isDisabled={disabled} onClick={network}>
          管理ネットワークを開く
        </Button>
        <Button
          variant="secondary"
          isDisabled={disabled || !item.server.enabled}
          onClick={images}
        >
          Image の配置状況を開く
        </Button>
      </div>
      <Title headingLevel="h3">Project 別の利用状況</Title>
      {!item.usage_error && (
        <p>
          未撤去の管理ラボ {item.labs?.length ?? 0} 件　／　保存済みの稼働台数{" "}
          {!observed.length && item.labs?.length
            ? "未確認"
            : observed.reduce(
                (n: number, l: any) => n + l.observation.running,
                0,
              ) + " 台"}
          {!!observed.length &&
            observed.length < item.labs.length &&
            "（稼働未確認のラボを除く）"}
        </p>
      )}
    </>
  );
}
