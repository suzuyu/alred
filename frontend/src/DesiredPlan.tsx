import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  FormSelect,
  FormSelectOption,
  TextInput,
} from "@patternfly/react-core";
import { CliCode, InlineJob } from "./OfflineAnalysis";

type BeforeCandidate = {
  id: string;
  change_id: string;
  completed_at: string;
  assessment: string;
  input_source: string;
  profiles: string[];
};

function eligibleBefore(item?: BeforeCandidate): item is BeforeCandidate {
  return item?.input_source === "device" && item.profiles.includes("nxos-overlay");
}

/** Candidate identity and placements are immutable; no second resource editor. */
export function DesiredPlan({
  project,
  scope,
  candidate,
  request,
  allocationCandidate,
  fixedForwarding,
  fixedBefore,
}: {
  allocationCandidate?: any;
  fixedForwarding?: any;
  fixedBefore?: BeforeCandidate;
  project: string;
  scope: string;
  candidate: any;
  request: (path: string, body?: object) => Promise<any>;
}) {
  const lockedBefore = !!fixedForwarding;
  const [candidates, setCandidates] = useState<BeforeCandidate[]>([]);
  const [before, setBefore] = useState(fixedForwarding?.before_job || "");
  const [error, setError] = useState("");
  const [loadingBefore, setLoadingBefore] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const busy = (!lockedBefore && loadingBefore) || submitting;
  const items = lockedBefore
    ? [fixedBefore].filter(eligibleBefore)
    : candidates;
  const latestRequest = useRef(request);
  useEffect(() => {
    latestRequest.current = request;
  }, [request]);
  const [prohibitSave, setProhibitSave] = useState(false);
  const [ack, setAck] = useState(false);
  const [reason, setReason] = useState("");
  const [password, setPassword] = useState("");
  const [preview, setPreview] = useState<any>(null);
  const [job, setJob] = useState<any>(null);
  const [refresh, setRefresh] = useState(0);
  const base = `projects/${project}/overlay-plan`;
  const selected = items.find((v) => v.id === before);
  useEffect(() => {
    if (lockedBefore) return;
    let live = true;
    setLoadingBefore(true);
    void latestRequest.current(
      `projects/${project}/health-before-candidates?scope_id=${encodeURIComponent(scope)}`,
    )
      .then((v) => {
        if (live) setCandidates(v.items.filter(eligibleBefore));
      })
      .catch((e) => {
        if (live) setError(e.message);
      })
      .finally(() => {
        if (live) setLoadingBefore(false);
      });
    return () => {
      live = false;
    };
  }, [project, scope, refresh, lockedBefore]);
  async function act(fn: () => Promise<void>) {
    setSubmitting(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSubmitting(false);
    }
  }
  return (
    <section aria-label="希望状態からの変更計画">
      <h3>変更計画へ引き渡す</h3>
      <p>
        保存した候補の入力・対象機器を固定します。収集・正常性確認で取得した
        Before
        を選択してください。計画作成では機器へ接続せず、管理状態も採用しません。
      </p>
      <Alert
        isInline
        variant="info"
        title="実行計画は Before を基準に作成します"
      >
        生成確認に使った保存 Config だけでは投入できません。新しい Before
        の構成・正常性・依存関係を検査し、結果内で生成 Config
        と承認条件を確認します。
      </Alert>
      {error && <Alert isInline variant="danger" title={error} />}
      <label>
        nxos-overlay を含む機器収集の Before
        <FormSelect
          aria-label="希望状態計画の Before"
          value={before}
          isDisabled={busy || !!job || !!fixedForwarding}
          onChange={(_, v) => {
            setBefore(v);
            setPreview(null);
            setAck(false);
            setReason("");
            setPassword("");
          }}
        >
          <FormSelectOption value="" label="Before を選択してください" />
          {items.map((v) => (
            <FormSelectOption
              key={v.id}
              value={v.id}
              label={`${v.change_id} / ${v.completed_at} / ${v.assessment}`}
            />
          ))}
        </FormSelect>
      </label>
      {!lockedBefore && (
        <Button
          variant="link"
          isDisabled={busy || !!job}
          onClick={() => setRefresh((v) => v + 1)}
        >
          Before 候補を更新
        </Button>
      )}
      {!busy && !items.length && (
        <p>
          利用できる Before がありません。対象 Fabric で nxos-overlay の Before
          を機器から収集してください。
        </p>
      )}
      <Checkbox
        id="desired-plan-prohibit-save"
        label="この計画では設定保存を禁止する"
        description="投入後と切り戻し後の両方に適用します。"
        isChecked={prohibitSave}
        isDisabled={busy || !!job}
        onChange={(_, checked) => {
          setProhibitSave(checked);
          setPreview(null);
        }}
      />
      {selected?.assessment === "FAIL" && (
        <fieldset disabled={busy || !!job}>
          <legend>FAIL Before の確認</legend>
          <p>
            収集結果の根拠を確認してください。観測不足・解析不能は受け入れできません。
          </p>
          <InlineJob key={before} ident={before} request={request} />
          <Checkbox
            id="desired-plan-accept-fail"
            label="FAIL の根拠を確認して計画に使用する"
            isChecked={ack}
            onChange={(_, v) => {
              setAck(v);
              setPreview(null);
            }}
          />
          <label>
            受入理由
            <TextInput
              value={reason}
              onChange={(_, v) => {
                setReason(v);
                setPreview(null);
              }}
            />
          </label>
          <label>
            ログインパスワード（本人確認）
            <TextInput
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(_, v) => {
                setPassword(v);
                setPreview(null);
              }}
            />
          </label>
        </fieldset>
      )}
      <Button
        isDisabled={
          busy ||
          !!job ||
          !selected ||
          (selected?.assessment === "FAIL" &&
            (!ack || !reason.trim() || !password))
        }
        onClick={() =>
          void act(async () => {
            const result = await request(base + "-preview", {
              scope_id: scope,
              before_job: before,
              desired_candidate_id: candidate.id,
              prohibit_save: prohibitSave,
              forwarding_request: fixedForwarding?.request || null,
              forwarding_confirmation: fixedForwarding?.confirmation || null,
              allocation_candidate: allocationCandidate || null,
              acknowledge_before_fail: ack,
              before_fail_reason: ack ? reason : "",
              before_fail_password: ack ? password : "",
            });
            setPreview({ ...result, request_key: crypto.randomUUID() });
            setPassword("");
          })
        }
      >
        入力と対象を確認
      </Button>
      {preview && (
        <section aria-label="希望状態計画の固定入力">
          <p>設定対象：{preview.targets.join(", ")}</p>
          <p>観測対象：{preview.observers.join(", ")}</p>
          {preview.cli && <CliCode code={preview.cli} label="同等の CLI" />}
          {preview.cli && fixedForwarding && (
            <p>
              CLI では同じ Fabric の --runtime-config と、ご自身の --work-lease
              も指定してください。Web の予約認証情報は出力しません。
            </p>
          )}
          <Button
            isDisabled={busy || !!job}
            onClick={() =>
              void act(async () => {
                setJob(
                  await request(base + "-jobs", {
                    scope_id: scope,
                    confirmation: preview.confirmation,
                    request_key: preview.request_key,
                  }),
                );
              })
            }
          >
            変更計画を作成
          </Button>
        </section>
      )}
      {job && <InlineJob key={job.id} ident={job.id} request={request} />}
    </section>
  );
}
