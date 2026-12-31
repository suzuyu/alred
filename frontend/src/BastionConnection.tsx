import React, { useEffect, useState, useId } from "react";
import {
  Alert,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";

export function BastionConnection({
  project,
  scope,
  request,
  value,
  onChange,
  lockedRoute,
  selectOnlyRoute = false,
  routesPath,
  purpose = "bastion",
  disabled = false,
  onChoices,
  initialAuth,
  labelOverride,
  setupLogin = false,
  compactStoredKey = false,
}: {
  project: string;
  scope: string;
  request: (path: string, body?: object) => Promise<any>;
  lockedRoute?: string;
  selectOnlyRoute?: boolean;
  routesPath?: string;
  purpose?: "bastion" | "server";
  disabled?: boolean;
  onChoices?: (items: any[], state: "loading" | "ready" | "error") => void;
  initialAuth?: { method: string; username: string; route_id?: string };
  labelOverride?: string;
  setupLogin?: boolean;
  compactStoredKey?: boolean;
  value: any;
  onChange: (v: any) => void;
}) {
  const formId = useId();
  const label =
    labelOverride || (purpose === "server" ? "実行サーバー SSH" : "SSH 踏み台");
  const [items, setItems] = useState<any[]>([]);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setItems([]);
    onChoices?.([], "loading");
    setError("");
    if (!initialAuth?.route_id) onChange(null);
    if ((project && scope) || routesPath)
      void request(
        routesPath ||
          `projects/${project}/ssh-bastion-routes?scope_id=${encodeURIComponent(scope)}`,
      )
        .then((v) => {
          if (active) {
            const choices = lockedRoute
              ? v.items.filter((r: any) => r.id === lockedRoute)
              : v.items;
            setItems(choices);
            onChoices?.(choices, "ready");
            const choice = initialAuth?.route_id
              ? choices.find(
                  (r: any) =>
                    r.id === initialAuth.route_id &&
                    r.methods.includes(initialAuth.method),
                )
              : (lockedRoute || selectOnlyRoute) && choices.length === 1
                ? choices[0]
                : null;
            if (initialAuth?.route_id && !choice) onChange(null);
            if (choice)
              onChange({
                route_id: choice.id,
                method:
                  initialAuth && choice.methods.includes(initialAuth.method)
                    ? initialAuth.method
                    : choice.default_method,
                username: initialAuth?.username || "",
                password: "",
                key_passphrase: "",
              });
          }
        })
        .catch((e) => {
          if (active) {
            onChoices?.([], "error");
            if (initialAuth?.route_id) onChange(null);
            setError(e.message);
          }
        });
    return () => {
      active = false;
    };
  }, [project, scope, lockedRoute, routesPath, selectOnlyRoute]);
  const route = items.find((r) => r.id === value?.route_id);
  const update = (v: object) => onChange({ ...value, ...v });
  if (
    compactStoredKey &&
    route &&
    items.length === 1 &&
    route.methods.length === 1 &&
    value.method === "stored-key"
  )
    return (
      <section aria-label={label + " の接続設定"}>
        <p>SSH 経路　{route.id} ／ {route.profile_id}（保存済み鍵）</p>
        <details>
          <summary>鍵のパスフレーズを入力（必要な場合のみ）</summary>
          <label>
            SSH 鍵のパスフレーズ（今回のみ）
            <TextInput
              id={formId + "-passphrase"}
              isDisabled={disabled}
              type="password"
              value={value.key_passphrase}
              onChange={(_, key_passphrase) => update({ key_passphrase })}
              autoComplete="off"
            />
          </label>
        </details>
      </section>
    );
  return (
    <section
      aria-label={
        purpose === "server" ? `${label} の接続設定` : "SSH 踏み台の接続設定"
      }
    >
      <fieldset
        disabled={disabled}
        style={{ border: 0, padding: 0, margin: 0 }}
      >
        <Title headingLevel="h3">
          {setupLogin ? "SSH 接続情報（現在ログインできるユーザー）" : label}
        </Title>
        {setupLogin && (
          <p>
            初回診断には現在 SSH
            接続できるユーザーを指定します。ラボの運用ユーザーは下で選びます。
          </p>
        )}
        {error && <Alert isInline variant="warning" title={error} />}
        <FormGroup
          label={purpose === "server" ? `${label} 経路` : "SSH 踏み台経路"}
          fieldId={`${formId}-route`}
        >
          <FormSelect
            id={`${formId}-route`}
            value={value?.route_id || ""}
            onChange={(_, id) => {
              const r = items.find((r) => r.id === id);
              onChange(
                r
                  ? {
                      route_id: r.id,
                      method: r.default_method,
                      username: "",
                      password: "",
                      key_passphrase: "",
                    }
                  : null,
              );
            }}
          >
            <FormSelectOption
              value=""
              label={
                lockedRoute
                  ? purpose === "server"
                    ? "固定した経路を読み込み中"
                    : "before の固定経路を読み込み中"
                  : purpose === "server"
                    ? "経路を選択してください"
                    : "直接接続"
              }
            />
            {items.map((r) => (
              <FormSelectOption
                key={r.id}
                value={r.id}
                label={`${r.id} / ${r.profile_id}`}
              />
            ))}
          </FormSelect>
        </FormGroup>
        {route && (
          <>
            <p>
              {purpose === "server"
                ? "選択した実行サーバー自体へ接続します。"
                : "踏み台と機器の認証は別です。"}
              ここで入力する password／passphrase
              は今回の確認・実行にだけ使用し、保存しません。経路を利用できない場合、直接接続へ切り替えません。
            </p>
            <FormGroup
              label={
                purpose === "server"
                  ? `${label} の認証方式`
                  : "踏み台の認証方式"
              }
              fieldId={`${formId}-method`}
            >
              <FormSelect
                id={`${formId}-method`}
                value={value.method}
                onChange={(_, method) =>
                  update({
                    method,
                    username: "",
                    password: "",
                    key_passphrase: "",
                  })
                }
              >
                {route.methods.map((m: string) => (
                  <FormSelectOption
                    key={m}
                    value={m}
                    label={
                      m === "runtime-password"
                        ? "今回だけ username／password 入力"
                        : "保存済み鍵"
                    }
                  />
                ))}
              </FormSelect>
            </FormGroup>
            {value.method === "runtime-password" ? (
              <>
                <FormGroup
                  label={
                    purpose === "server"
                      ? setupLogin
                        ? "SSH ログインユーザー名"
                        : `${label} ユーザー名`
                      : "踏み台ユーザー名"
                  }
                  fieldId={`${formId}-user`}
                >
                  <TextInput
                    id={`${formId}-user`}
                    value={value.username}
                    onChange={(_, username) => update({ username })}
                    autoComplete="off"
                  />
                </FormGroup>
                <FormGroup
                  label={
                    purpose === "server"
                      ? setupLogin
                        ? "SSH ログインパスワード（今回だけ）"
                        : `${label} パスワード（今回だけ）`
                      : "踏み台パスワード（今回だけ）"
                  }
                  fieldId={`${formId}-password`}
                >
                  <TextInput
                    id={`${formId}-password`}
                    type="password"
                    value={value.password}
                    onChange={(_, password) => update({ password })}
                    autoComplete="off"
                  />
                </FormGroup>
              </>
            ) : (
              <FormGroup
                label={
                  purpose === "server"
                    ? `${label} の鍵 passphrase（必要な場合）`
                    : "踏み台の鍵 passphrase（必要な場合）"
                }
                fieldId={`${formId}-passphrase`}
              >
                <TextInput
                  id={`${formId}-passphrase`}
                  type="password"
                  value={value.key_passphrase}
                  onChange={(_, key_passphrase) => update({ key_passphrase })}
                  autoComplete="off"
                />
              </FormGroup>
            )}
          </>
        )}
      </fieldset>
    </section>
  );
}
