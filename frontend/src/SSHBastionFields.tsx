import React, { useState } from "react";
import { SSHCredentialInput } from "./SSHCredentialInput";
import {
  Alert,
  Button,
  Checkbox,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";

// Credentials themselves never enter this document or its preview/history.
export function SSHBastionFields({
  value,
  onChange,
  sourceId,
  request,
}: {
  value: any;
  onChange: (v: any) => void;
  sourceId: string;
  request: (path: string, body?: object) => Promise<any>;
}) {
  const [profileId, setProfileId] = useState("");
  const [routeId, setRouteId] = useState("");
  const profiles = value.ssh_profiles;
  const routes = value.ssh_routes;
  function change(kind: string, id: string, patch: any) {
    onChange({
      ...value,
      [kind]: { ...value[kind], [id]: { ...value[kind][id], ...patch } },
    });
  }
  function remove(kind: string, id: string) {
    const items = { ...value[kind] };
    delete items[id];
    onChange({ ...value, [kind]: items });
  }
  function valid(id: string, items: any) {
    return (
      /^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/.test(id) &&
      !(id in items) &&
      id !== "direct"
    );
  }
  function text(
    label: string,
    id: string,
    v: any,
    update: (v: string) => void,
    type: "text" | "number" = "text",
  ) {
    return (
      <FormGroup label={label} fieldId={id}>
        <TextInput
          id={id}
          type={type}
          value={v ?? ""}
          onChange={(_, next) => update(next)}
        />
      </FormGroup>
    );
  }
  function list(
    label: string,
    id: string,
    values: string[],
    update: (v: string[]) => void,
  ) {
    return (
      <fieldset>
        <legend>{label}</legend>
        {values.map((v, i) => (
          <div key={i}>
            {text(`${label} ${i + 1}`, `${id}-${i}`, v, (next) =>
              update(values.map((old, j) => (j === i ? next : old))),
            )}
            <Button
              variant="link"
              aria-label={`${label} ${i + 1} を削除`}
              onClick={() => update(values.filter((_, j) => j !== i))}
            >
              削除
            </Button>
          </div>
        ))}
        <Button variant="secondary" onClick={() => update([...values, ""])}>
          {label} を追加
        </Button>
      </fieldset>
    );
  }
  return (
    <>
      <Alert
        isInline
        variant="info"
        title="登録したホスト鍵だけを信頼します。既知ホスト鍵ファイルと鍵参照は、この定義の保存先からの相対パスです。秘密の鍵本文・パスワードを YAML に記載しないでください。"
      />
      <Title headingLevel="h2">SSH 接続先</Title>
      {Object.entries(profiles).map(([id, p]: [string, any]) => {
        const update = (patch: any) => change("ssh_profiles", id, patch);
        const used = Object.values(routes).some((r: any) =>
          r.hops.includes(id),
        );
        return (
          <fieldset key={id}>
            <legend>接続先: {id}</legend>
            {p.server_via && <p>実行サーバーへの踏み台経路　{p.server_via}</p>}
            {text("Hostname／IP", `ssh-${id}-host`, p.host, (host) =>
              update({ host }),
            )}
            {text(
              "SSH port",
              `ssh-${id}-port`,
              p.port,
              (port) => update({ port: Number(port) }),
              "number",
            )}
            {text(
              "既知ホスト鍵ファイル",
              `ssh-${id}-trust`,
              p.host_key_ref,
              (host_key_ref) => update({ host_key_ref }),
            )}
            <p>
              接続先の公開鍵を検証する known_hosts
              です。ログイン用の秘密鍵とは別です。保存後に画面下の「SSH
              ホスト鍵」の確認・登録を利用してください。
            </p>
            {list(
              "許可 Project ID（全 Project は *）",
              `ssh-${id}-projects`,
              p.allowed_projects,
              (allowed_projects) => update({ allowed_projects }),
            )}
            {list(
              "用途（bastion／server）",
              `ssh-${id}-purposes`,
              p.purposes,
              (purposes) => update({ purposes }),
            )}
            <FormGroup label="許可する認証方式" fieldId={`ssh-${id}-methods`}>
              <FormSelect
                id={`ssh-${id}-methods`}
                value={
                  p.allowed_auth_methods.length === 2
                    ? "both"
                    : p.allowed_auth_methods[0]
                }
                onChange={(_, method) => {
                  const methods =
                    method === "both"
                      ? ["stored-key", "runtime-password"]
                      : [method];
                  update({
                    allowed_auth_methods: methods,
                    default_auth_method: methods.includes(p.default_auth_method)
                      ? p.default_auth_method
                      : methods[0],
                  });
                }}
              >
                <FormSelectOption
                  value="runtime-password"
                  label="今回だけ password 入力"
                />
                <FormSelectOption value="stored-key" label="鍵参照" />
                <FormSelectOption
                  value="both"
                  label="鍵参照／今回だけ password 入力"
                />
              </FormSelect>
            </FormGroup>
            <FormGroup label="既定の認証方式" fieldId={`ssh-${id}-default`}>
              <FormSelect
                id={`ssh-${id}-default`}
                value={p.default_auth_method}
                onChange={(_, default_auth_method) =>
                  update({ default_auth_method })
                }
              >
                {p.allowed_auth_methods.map((method: string) => (
                  <FormSelectOption
                    key={method}
                    value={method}
                    label={method}
                  />
                ))}
              </FormSelect>
            </FormGroup>
            {p.allowed_auth_methods.includes("stored-key") && (
              <>
                {text(
                  "鍵で使用する SSH ユーザー",
                  `ssh-${id}-user`,
                  p.username,
                  (username) => update({ username }),
                )}
                {text(
                  "秘密鍵ファイルの参照",
                  `ssh-${id}-key`,
                  p.credential_ref,
                  (credential_ref) => update({ credential_ref }),
                )}
                <SSHCredentialInput
                  sourceId={sourceId}
                  profileId={id}
                  request={request}
                  onRegistered={(credential_ref) => update({ credential_ref })}
                />
              </>
            )}
            {p.allowed_users &&
              list(
                "許可する実行時 SSH ユーザー",
                `ssh-${id}-users`,
                p.allowed_users,
                (allowed_users) => update({ allowed_users }),
              )}
            <Checkbox
              id={`ssh-${id}-enabled`}
              label="接続先を有効化"
              isChecked={p.enabled}
              onChange={(_, enabled) => update({ enabled })}
            />
            {text(
              "接続先の版",
              `ssh-${id}-revision`,
              p.revision,
              (revision) => update({ revision: Number(revision) }),
              "number",
            )}
            <Button
              variant="danger"
              isDisabled={used}
              onClick={() => remove("ssh_profiles", id)}
            >
              接続先 {id} を削除
            </Button>
            {used && <p>経路から参照されているため削除できません。</p>}
          </fieldset>
        );
      })}
      {text("新しい接続先 ID", "ssh-new-profile", profileId, setProfileId)}
      <Button
        variant="secondary"
        isDisabled={!valid(profileId, profiles)}
        onClick={() => {
          onChange({
            ...value,
            ssh_profiles: {
              ...profiles,
              [profileId]: {
                host: "",
                port: 22,
                host_key_ref: "",
                allowed_auth_methods: ["runtime-password"],
                default_auth_method: "runtime-password",
                allowed_projects: [],
                purposes: ["bastion"],
                enabled: false,
                revision: 1,
              },
            },
          });
          setProfileId("");
        }}
      >
        接続先を追加
      </Button>
      <Title headingLevel="h2">踏み台経路</Title>
      {Object.entries(routes).map(([id, r]: [string, any]) => {
        const update = (patch: any) => change("ssh_routes", id, patch);
        return (
          <fieldset key={id}>
            <legend>経路: {id}</legend>
            <FormGroup label="共通 SSH 接続先" fieldId={`route-${id}-hop`}>
              <FormSelect
                id={`route-${id}-hop`}
                value={r.hops[0] || ""}
                onChange={(_, hop) => update({ hops: [hop] })}
              >
                <FormSelectOption value="" label="選択してください" />
                {Object.keys(profiles).map((p) => (
                  <FormSelectOption key={p} value={p} label={p} />
                ))}
              </FormSelect>
            </FormGroup>
            {list(
              "経路の許可 Project ID（全 Project は *）",
              `route-${id}-projects`,
              r.allowed_projects,
              (allowed_projects) => update({ allowed_projects }),
            )}
            {list(
              "許可実行元（cli／web）",
              `route-${id}-origins`,
              r.allowed_origins,
              (allowed_origins) => update({ allowed_origins }),
            )}
            <fieldset>
              <legend>許可する機器宛先</legend>
              {r.allowed_destinations.map((d: any, i: number) => {
                const dest = (patch: any) =>
                  update({
                    allowed_destinations: r.allowed_destinations.map(
                      (old: any, j: number) =>
                        j === i ? { ...old, ...patch } : old,
                    ),
                  });
                return (
                  <div key={i}>
                    {text(
                      "宛先 CIDR",
                      `route-${id}-cidr-${i}`,
                      d.cidr,
                      (cidr) => dest({ cidr }),
                    )}
                    {list(
                      "宛先 port",
                      `route-${id}-ports-${i}`,
                      d.ports.map(String),
                      (ports) => dest({ ports: ports.map(Number) }),
                    )}
                    <Button
                      variant="link"
                      onClick={() =>
                        update({
                          allowed_destinations: r.allowed_destinations.filter(
                            (_: any, j: number) => i !== j,
                          ),
                        })
                      }
                    >
                      宛先 {i + 1} を削除
                    </Button>
                  </div>
                );
              })}
              <Button
                variant="secondary"
                onClick={() =>
                  update({
                    allowed_destinations: [
                      ...r.allowed_destinations,
                      { cidr: "", ports: [22] },
                    ],
                  })
                }
              >
                宛先を追加
              </Button>
            </fieldset>
            {text(
              "最大同時接続数",
              `route-${id}-connections`,
              r.max_connections ?? 10,
              (max_connections) =>
                update({ max_connections: Number(max_connections) }),
              "number",
            )}
            {text(
              "経路の版",
              `route-${id}-revision`,
              r.revision,
              (revision) => update({ revision: Number(revision) }),
              "number",
            )}
            <Checkbox
              id={`route-${id}-enabled`}
              label="経路を有効化"
              isChecked={r.enabled ?? true}
              onChange={(_, enabled) => update({ enabled })}
            />
            <Button variant="danger" onClick={() => remove("ssh_routes", id)}>
              経路 {id} を削除
            </Button>
          </fieldset>
        );
      })}
      {text("新しい経路 ID", "ssh-new-route", routeId, setRouteId)}
      <Button
        variant="secondary"
        isDisabled={!valid(routeId, routes) || !Object.keys(profiles).length}
        onClick={() => {
          onChange({
            ...value,
            ssh_routes: {
              ...routes,
              [routeId]: {
                hops: [Object.keys(profiles)[0]],
                allowed_origins: ["cli"],
                allowed_projects: [],
                allowed_destinations: [],
                max_connections: 10,
                enabled: false,
                revision: 1,
              },
            },
          });
          setRouteId("");
        }}
      >
        経路を追加
      </Button>
      <p>
        削除を含め、フォームの変更は「差分を確認」後に保存して初めて反映されます。定義更新後は
        CLI でも固定済みの経路との一致を再確認します。
      </p>
    </>
  );
}
