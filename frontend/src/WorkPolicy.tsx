import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Checkbox,
  FormSelect,
  FormSelectOption,
  TextInput,
  Title,
} from "@patternfly/react-core";
export function WorkPolicy({
  scope,
  request,
}: {
  scope: string;
  request: (path: string, body?: object) => Promise<any>;
}) {
  const [value, setValue] = useState<any>(null),
    [rules, setRules] = useState<any[]>([]),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [password, setPassword] = useState(""),
    [reason, setReason] = useState(""),
    [tick, setTick] = useState(0),
    [inherit, setInherit] = useState(false);
  const [categories, setCategories] = useState<string[]>([]);
  const [days, setDays] = useState("7"),
    [maxDays, setMaxDays] = useState("30");
  useEffect(() => {
    let live = true;
    setValue(null);
    if (scope)
      void request(`iam/scopes/${scope}/work-policy`)
        .then((v) => {
          if (live) {
            setValue(v);
            setCategories(v.acceptance_categories);
            setDays(String(v.approval_lifetime.default_days));
            setMaxDays(String(v.approval_lifetime.max_days));
            setRules(
              v.rules.map((r: any) => ({
                id: r.id,
                phase: r.phase,
                roles: r.roles,
                reason: r.reason,
              })),
            );
            setInherit(v.inherits);
          }
        })
        .catch((e) => {
          if (live) setError(e.message);
        });
    return () => {
      live = false;
    };
  }, [scope, tick]);
  async function save(reset = false) {
    setBusy(true);
    setError("");
    try {
      await request(`iam/scopes/${scope}/work-policy`, {
        revision: value.revision,
        acceptance_categories: reset || inherit ? null : categories,
        approval_lifetime:
          reset || inherit
            ? null
            : { default_days: Number(days), max_days: Number(maxDays) },
        rules: reset || inherit ? null : rules,
        current_password: password,
        reason,
      });
      setTick((t) => t + 1);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
      setPassword("");
    }
  }
  return (
    <Card>
      <CardBody>
        <Title headingLevel="h1">作業ポリシー</Title>
        <p>
          自動実行時の WARN
          は標準では停止します。許可した項目でも、取得済みの状態が事前と同じと確認できる場合だけ継続します。FAIL・UNKNOWN・収集不足・設定競合は許可できません。
        </p>
        {error && <Alert isInline variant="danger" title={error} />}{" "}
        {!scope && <p>Project または基盤を選択してください。</p>}
        {value && (
          <>
            <p>
              設定元：{value.sources.map((s: any) => s.name).join(" → ")} ／
              実効許可 {value.rules.length} 項目
            </p>
            <p>
              実行中の作業には、新たな許可を遡及適用しません。取消は次の工程判断に反映します。
            </p>
            {value.editable && (
              <Checkbox
                id="work-policy-inherit"
                label="標準／上位設定を継承"
                isChecked={inherit}
                onChange={(_, v) => setInherit(v)}
              />
            )}
            <section
              aria-label="手動で受け入れ可能な警告"
              className="approval-lifetime-settings"
            >
              <Title headingLevel="h2">手動で受け入れ可能な警告</Title>
              <p>
                対象機器の受入権限・理由・本人確認が必要です。競合・未取得・結果不明は受け入れられません。未検証の機種・OS
                は、有効な元承認と同じ計画に限ります。
              </p>
              {[
                ["health", "正常性 WARN／FAIL"],
                ["capability_unverified", "未検証の機種・OS"],
              ].map(([key, label]) => (
                <Checkbox
                  key={key}
                  id={`acceptance-${key}`}
                  label={label}
                  isChecked={categories.includes(key)}
                  isDisabled={!value.editable || inherit}
                  onChange={(_, v) =>
                    setCategories(
                      v
                        ? [...categories, key]
                        : categories.filter((c) => c !== key),
                    )
                  }
                />
              ))}
            </section>
            <section
              className="approval-lifetime-settings"
              aria-label="承認期限の設定"
            >
              <Title headingLevel="h2">承認期限</Title>
              <p>
                新しい承認の既定値です。保存済みの承認期限は延長しません。基盤では上位の最大期間以内に制限できます。
              </p>
              <label>
                既定期間（日）
                <TextInput
                  aria-label="承認の既定期間（日）"
                  type="number"
                  min={1}
                  max={30}
                  value={days}
                  onChange={(_, v) => setDays(v)}
                  isDisabled={!value.editable || inherit}
                />
              </label>
              <label>
                最大期間（日）
                <TextInput
                  aria-label="承認の最大期間（日）"
                  type="number"
                  min={1}
                  max={30}
                  value={maxDays}
                  onChange={(_, v) => setMaxDays(v)}
                  isDisabled={!value.editable || inherit}
                />
              </label>
            </section>
            <table className="account-table" aria-label="自動継続する WARN">
              <thead>
                <tr>
                  <th>確認項目・版</th>
                  <th>工程</th>
                  <th>機器 role</th>
                  <th>理由</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {rules.map((r, i) => (
                  <tr key={i}>
                    <td>
                      {r.id}
                      <small>
                        {
                          value.choices.find((c: any) => c.id === r.id)
                            ?.profile_version
                        }
                      </small>
                    </td>
                    <td>
                      <FormSelect
                        aria-label={`WARN 工程 ${i + 1}`}
                        value={r.phase}
                        isDisabled={!value.editable || inherit}
                        onChange={(_, v) =>
                          setRules(
                            rules.map((a, j) =>
                              j === i ? { ...a, phase: v } : a,
                            ),
                          )
                        }
                      >
                        <FormSelectOption value="before" label="Before" />
                        <FormSelectOption value="after" label="After" />
                      </FormSelect>
                    </td>
                    <td>
                      <TextInput
                        aria-label={`WARN role ${i + 1}`}
                        value={r.roles.join(",")}
                        isDisabled={!value.editable || inherit}
                        onChange={(_, v) =>
                          setRules(
                            rules.map((a, j) =>
                              j === i
                                ? {
                                    ...a,
                                    roles: v
                                      .split(",")
                                      .map((x) => x.trim())
                                      .filter(Boolean),
                                  }
                                : a,
                            ),
                          )
                        }
                      />
                    </td>
                    <td>
                      <TextInput
                        aria-label={`WARN 理由 ${i + 1}`}
                        value={r.reason}
                        isDisabled={!value.editable || inherit}
                        onChange={(_, v) =>
                          setRules(
                            rules.map((a, j) =>
                              j === i ? { ...a, reason: v } : a,
                            ),
                          )
                        }
                      />
                    </td>
                    <td>
                      <Button
                        variant="link"
                        isDisabled={!value.editable || inherit}
                        onClick={() =>
                          setRules(rules.filter((_, j) => i !== j))
                        }
                      >
                        削除
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!rules.length && <p>WARN は停止して確認します。</p>}
            {value.editable && (
              <>
                <FormSelect
                  aria-label="WARN 許可項目を追加"
                  value=""
                  isDisabled={inherit}
                  onChange={(_, v) => {
                    if (v)
                      setRules([
                        ...rules,
                        { id: v, phase: "after", roles: ["leaf"], reason: "" },
                      ]);
                  }}
                >
                  <FormSelectOption value="" label="確認項目を選択して追加" />
                  {value.choices.map((c: any) => (
                    <FormSelectOption
                      key={c.id}
                      value={c.id}
                      label={`${c.profile} ${c.profile_version} / ${c.check_id}（既存から変化なし）`}
                    />
                  ))}
                </FormSelect>
                <TextInput
                  aria-label="作業ポリシーの変更理由"
                  placeholder="変更理由"
                  value={reason}
                  onChange={(_, v) => setReason(v)}
                />
                <TextInput
                  type="password"
                  autoComplete="current-password"
                  aria-label="作業ポリシーのログインパスワード"
                  value={password}
                  onChange={(_, v) => setPassword(v)}
                />
                <Button
                  isDisabled={busy || !reason.trim() || !password}
                  onClick={() => void save()}
                >
                  保存
                </Button>
                <Button
                  variant="secondary"
                  isDisabled={busy || !reason.trim() || !password}
                  onClick={() => void save(true)}
                >
                  標準に戻す
                </Button>
              </>
            )}
          </>
        )}
      </CardBody>
    </Card>
  );
}
