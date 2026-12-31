import {LabReproduction,type Purpose,type Reviewed} from "./LabReproduction";
import { CapabilitySummary } from "./LabCapability";
import { StartupOptions, startupError, type Startup } from "./LabStartup";
import {useManagement} from "./LabNetworks";
import {RequiredImages} from "./ImageDistribution";
import React, { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  Form,
  FormGroup,
  FormSelect,
  FormSelectOption,
  TextArea,
  TextInput,
  Title,
} from "@patternfly/react-core";
import { labJob, LabSteps, useLabNavigation } from "./LabNavigation";
import { DeliveryOptions, GenerationReview, postBoot, legacyDelivery } from "./LabDelivery";
import { MaterialResult } from "./LabMaterialDiff";
import { VirtualLabs } from "./VirtualLabs";
import { JobProgress } from "./JobProgress";
import { useJobState } from "./useJobState";
import { CliCode } from "./OfflineAnalysis";
import {
  LabSizing,
  endpointCounts,
  initialDesign,
  fixed,
  type Design,
} from "./LabSizing";
import {LabBuild,type BuildChoice,type Requirements} from "./LabBuild";
import { KindReview } from "./LabPlacement";
import { LabTransfer, placementLimit } from "./LabTransfer";
import { initialComposition, LabComposition, type Composition } from "./LabComposition";
import { downloadFile } from "./download";

type Request = (path: string, body?: object) => Promise<any>;

function SubnetPreview({request, base, yaml, locked}: {
  request: Request; base: string; yaml: string; locked: boolean;
}) {
  const [result, show] = useState("");
  const [busy, wait] = useState(false);
  const [error, fail] = useState(false);
  async function check() {
    wait(true);
    fail(false);
    show("");
    try {
      const value = await request(base + "/lab-subnet-preview", {lab_parameters: yaml});
      show("隔離用 IPv4 subnet（変換設定 YAML）　" + value.subnet);
    } catch (e) {
      fail(true);
      show((e as Error).message);
    } finally {
      wait(false);
    }
  }
  return <div>
    <Button variant="link" isDisabled={locked || busy} isLoading={busy} onClick={check}>
      YAML の管理 subnet を確認
    </Button>
    {result && <p role={error ? "alert" : "status"}>{result}</p>}
  </div>;
}

type LabIssue = {
  message: string;
  hosts?: string[];
  vlan?: number;
  port?: string;
  link_id?: string;
};
function Execution({
  report,
  id,
  request,
  completed,
  running,
  suspended,
}: {
  id: string;
  request: Request;
  completed: (v: any) => void;
  running: (v: boolean) => void;
  suspended: boolean;
  report?: (issue: LabIssue) => void;
}) {
  const { job, error } = useJobState(id, request, suspended);
  const [failure, setFailure] = useState("");
  useEffect(() => {
    let active = true;
    running(
      !job || ["queued", "running", "cancel_requested"].includes(job.state),
    );
    if (job?.state === "failed" && job.error)
      report?.({
        ...job.result?.lab_focus,
        message: job.result?.composition_error || job.error,
      });
    if (job?.state === "succeeded")
      request(`jobs/${id}/artifacts`)
        .then((v) => {
          if (active) completed(v);
        })
        .catch((e) => {
          if (active) setFailure(e.message);
        });
    return () => {
      active = false;
    };
  }, [id, job?.state]);
  return (
    <>
      {(error || failure) && (
        <Alert isInline variant="danger" title={error || failure} />
      )}
      {job && (
        <JobProgress
          job={job}
          label={
            (
              {
                queued: "Lab 生成待機中",
                running: "Lab 生成中",
                cancel_requested: "中断要求中",
                succeeded: "Lab 生成完了",
                failed: "Lab 生成失敗",
                cancelled: "Lab 生成中断",
              } as Record<string, string>
            )[job.state] || job.state
          }
        />
      )}
      {job?.error && (
        <Alert
          isInline
          variant="warning"
          title={job.result?.composition_error || job.error}
        >
          {report && (
            <Button
              variant="link"
              onClick={() => document.getElementById("lab-issues")?.focus()}
            >
              生成予定図で確認
            </Button>
          )}
        </Alert>
      )}
      {job && ["queued", "running"].includes(job.state) && (
        <Button
          variant="secondary"
          onClick={() =>
            request(`jobs/${id}/cancel`, {
              reason: "利用者による Lab 生成の中断",
            }).catch((e) => setFailure(e.message))
          }
        >
          生成を中断
        </Button>
      )}
    </>
  );
}

export function LabProjectPlan({
  list,
  additions,
  select,
  inputs,
  createLab,
  imported,
  resumeDraft,
  editPlan,
  regenerate,
  resetConditions,
  restore,
  inspect,
  project,
  request,
  change,
  openProjects,
  openImports,
}: {
  project: string;
  request: Request;
  change: (path: string, body: any, revision: number) => Promise<any>;
  inspect: (draft: import("./CollectionAssist").CollectionDraft) => void;
  list: boolean;
  additions?: boolean;
  select: (id: string) => void;
  inputs: () => void;
  createLab: () => void;
  imported?: string;
  resumeDraft?: boolean;
  editPlan?: string;
  regenerate?: boolean;
  resetConditions?: boolean;
  restore?: boolean;
  openProjects: () => void;
  openImports: () => void;
}) {
  const [inventory, setInventory] = useState<any>(null),
    [imports, setImports] = useState<any[]>([]);
  const { open, admin, projects, openServerSetting } = useLabNavigation();
  const epoch = React.useRef(0);
  const planKey = React.useRef("");
  const [unverified, confirmUnverified] = useState(false);
  const [startup, setStartup] = useState<Startup | null>(null);
  const [delivery,setDelivery]=useState(postBoot);
  const [baseline, setBaseline] = useState<any>(null);
  const [reviewed, reviewUpdate] = useState(false);
  const [source, setSource] = useState(imported || ""),
    [selected, setSelected] = useState<any>(null);
  const [ack, setAck] = useState(false),
    [lab, setLab] = useState("lab-a"),
    [subnet, setSubnet] = useState("192.0.2.0/24");
  const [templates, setTemplates] = useState<any>(null);
  const [templateChoice, setTemplateChoice] = useState("");
  const [templateOrigin, setTemplateOrigin] = useState<any>(null);
  const [parametersYaml, setParametersYaml] = useState("");
  const [previousParameters, setPreviousParameters] = useState("");
  const legacy = selected?.image_defaults?.legacy ?? {};
  const linuxDefault = legacy.linux || "";
  const [linuxOverride, setLinuxImage] = useState<string>();
  const [kindOverride, setKindImage] = useState<string>();
  const [nxOverride, setImage] = useState<string>(),
    [fabric, setFabric] = useState("lab-service"),
    [infra, setInfra] = useState("lab");
  const [fabricsYaml, setFabricsYaml] = useState(""),
    [password, setPassword] = useState(""),
    [reason, setReason] = useState("");
  const [progressVersion, refreshProgress] = React.useReducer(n => n + 1, 0);
  const [issue, setIssue] = useState<LabIssue>();
  const [estimate, setEstimate] = useState("");
  const [error, setError] = useState(""),
    [message, setMessage] = useState(""),
    [busy, setBusy] = useState(false),
    [running, setRunning] = useState(false);
  const [job, setJob] = useState(""),
    [result, setResult] = useState<any>(null),
    [cliOpen, setCliOpen] = useState(false),
    [planCli, setPlanCli] = useState("");
  const base = `projects/${project}`;
  const updating = !list && !!inventory && (!!inventory.current || !!editPlan);
  const initial = updating && !resetConditions ? {} : selected?.image_defaults?.values ?? {};
  const image = nxOverride ?? initial.cisco_n9kv ?? "";
  const linuxImage = linuxOverride ?? initial.linux ?? linuxDefault;
  const kindImage = kindOverride ?? initial["k8s-kind"] ?? "";
  const [draft, edit] = useState<Design | null>(null);
  const [limits, setLimits] = useState<Record<string, number>>({});
  const [editedComposition, setComposition] = useState<Composition | null>(null);
  const [reviewedComposition, confirmComposition] = useState<any>(null);
  const design = initialDesign(selected, resetConditions ? null : baseline, image, draft);
  // Omitting a section on update preserves published endpoints. Send an
  // explicit empty definition to preview their removal and reuse normal review.
  const composition = React.useMemo(() => editedComposition ?? (
    resetConditions && selected && baseline?.published_generation
      ? initialComposition(selected, design.hosts, {published_generation: baseline.published_generation})
      : null
  ), [editedComposition, resetConditions, selected, baseline, JSON.stringify(design.hosts)]);
  const n9kvCount = design.hosts.length + (composition?.spec.nodes || [])
    .filter(n => (n.kind ?? "cisco_n9kv") === "cisco_n9kv").length;
  const invalidStartup = !!startupError(startup, n9kvCount);
  const [purpose,setPurpose]=useState<Purpose | undefined>({purpose:"traffic"});
  const [reviewedVni,setReview]=useState<Reviewed>();
  const observed=Object.fromEntries(design.hosts.map(h=>[h,selected?.l3vni?.[h]??[]]));
  const profileStamp=selected?.image_defaults?.stamps?.[image]??selected?.image_defaults?.unknown_stamp;
  const needsReview=purpose && Object.values(observed).some(rows=>rows.length);
  const reviewKey=needsReview?JSON.stringify([source,selected?.archive_sha256,inventory?.revision,design.hosts,composition,image,profileStamp,purpose]):"";
  const reproduction=reviewedVni?.key===reviewKey?reviewedVni:undefined;
  async function previewReproduction(){
    const result=await request(base+"/lab-reproduction",{package_job:source,revision:inventory.revision,hosts:design.hosts,options:purpose,image,
      acknowledge_sensitive_config:ack,composition:composition?JSON.stringify({...composition,spec:{...composition.spec,selected:design.hosts}}):null});
    if(result.profile_sha256!==profileStamp)throw Error("Image の設定が変わりました。資料を再取得してください。");
    setReview({...result,key:reviewKey});
  }
  const invalid = (needsReview && !reproduction) || invalidStartup || !!selected &&
    (!design.hosts.length ||
      [design.defaults, ...Object.values(fixed(design).overrides)].some((row) =>
        Object.values(row).some(
          (n) => !Number.isInteger(n) || n < 1 || n > 2147483647,
        ),
      ));
  const existing = Object.keys(baseline?.hosts || {});
  const management = useManagement(request, list ? "" : project, lab,
    [...design.hosts, ...(composition?.spec.nodes || []).map(n=>n.hostname)], busy || running, invalidate, !!parametersYaml, updating);
  const effectiveSubnet = management.selection?.profile.subnet ?? subnet.trim();
  const missingManagement = management.blocked || (!parametersYaml && !effectiveSubnet);
  const [required,setRequired]=useState<Requirements>();
  const [choice,choose]=useState<BuildChoice>({scope:"generate"});
  const [ready,setReady]=useState(true);
  const [intent,freeze]=useState<BuildChoice>();
  useEffect(()=>{choose({scope:"generate"});freeze(undefined)},[project]);
  const profile=management.selection?.profile;
  const destination=profile?{id:profile.server,revision:profile.server_revision}:undefined;
  const endpoints = endpointCounts(composition, baseline);
  const hasKind = (endpoints?.kind ?? 0) > 0;
  const externalManagement = !!(management.external || management.selection || /\bexternal\b/.test(parametersYaml));
  const kindOptions = composition?.spec.kind_options;
  const kindLimits: string[] = [];
  if (hasKind) {
    if (!kindOptions)
      kindLimits.push("旧構成に取得設定がありません。「生成予定図・追加構成」の「kind の実行名」で「この実行名で取得設定を有効にする」を押してください。");
    else {
      if (Object.keys(kindOptions.names).length !== 1)
        kindLimits.push("管理起動できる kind クラスタは 1 つです。追加構成でクラスタ数を確認してください。");
      if (kindOptions.access === "offline")
        kindLimits.push("「オフライン」は配置専用です。閉域で起動するには、転送先の登録済みの閉域設定を選んでください。");
    }
  }
  const externalLinux = !hasKind && externalManagement && (endpoints?.linux ?? 0) > 0;
  const imageInputs={request,project,spec:composition?.spec,baseline,nx:design.hosts.length?image:"",linux:linuxImage,kind:kindImage||legacy["k8s-kind"]};
  const missing = selected
    ? existing.filter(
        (name) =>
          !design.hosts.includes(name) &&
          !composition?.spec.nodes.some(
            (n) => n.hostname === name && n.management !== "simulation",
          ),
      )
    : [];
  const added =
    selected && baseline
      ? design.hosts.filter((name: string) => !existing.includes(name))
      : [];
  const updateBlocked =
    updating &&
    (!baseline ||
      baseline.base !== inventory.current ||
      !reviewed ||
      !!missing.length ||
      !fabricsYaml.trim() ||
      (!resetConditions && !parametersYaml.trim()) ||
      lab !== baseline.lab_id);
  useEffect(() => {
    if (
      !updating ||
      inventory.backend !== "containerlab" ||
      !inventory.can_manage
    )
      return;
    let active = true;
    setBaseline(null);
    reviewUpdate(false);
    request(base + "/lab-update" + (editPlan ? "?plan_id=" + editPlan + (restore ? "&restore=true" : "") : ""))
      .then((v) => {
        if (!active) return;
        if (v.base !== inventory.current)
          throw Error("台帳が変わりました。画面を開き直してください。");
        const kinds = v.profile.topology.kinds;
        setLab(v.lab_id);
        setSubnet(v.subnet);
        setParametersYaml(resetConditions ? "" : v.lab_parameters);
        setTemplateOrigin(null);
        setPreviousParameters("");
        setFabricsYaml(v.fabrics);
        if (resetConditions) {
          setImage(undefined);
          setLinuxImage(undefined);
          setKindImage(undefined);
          setPurpose({ purpose: "traffic" });
          setStartup(null);
          setDelivery(postBoot);
          setComposition(null);
          edit(null);
        } else {
          setImage(kinds.cisco_n9kv.image);
          setLinuxImage(kinds.linux?.image);
          setKindImage(kinds["k8s-kind"]?.image || "");
          setPurpose(v.design?.reproduction);
          setStartup(v.design?.n9kv_startup ?? null);
          setDelivery(v.design?.delivery ?? legacyDelivery);
          setComposition(v.composition || null);
        }
        setReview(undefined);
        setBaseline(v);
        if (editPlan && v.import_job) setSource(v.import_job);

      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [updating, inventory?.current, project, editPlan, restore, resetConditions]);
  const [inventoryRefresh, reloadInventory] = useState(0);
  async function load() {
    const [state, list] = await Promise.all([
      request(`${base}/inventory`),
      request(
        `jobs?project_id=${encodeURIComponent(project)}&kind=evidence-import`,
      ),
    ]);
    setInventory(state);
    setImports(
      list.items.filter((j: any) => j.state === "succeeded" && !j.data_expired),
    );
    if (state.lab) setLab(state.lab.lab_id);
    return state;
  }
  const [loadingImports, setLoadingImports] = useState(false);
  const [refreshImports, refresh] = useState(0);
  useEffect(() => {
    if (!project) return;
    let active = true;
    request(`${base}/inventory`)
      .then((state) => {
        if (!active) return;
        setInventory(state);
        if (state.lab) setLab(state.lab.lab_id);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [project, inventoryRefresh]);
  useEffect(() => {
    if (!project || list) return;
    let active = true;
    let timer: number | undefined;
    async function update() {
      try {
        const jobs = await request(
          `jobs?project_id=${encodeURIComponent(project)}&kind=evidence-import`,
        );
        if (!active) return;
        const pending = jobs.items.some((j: any) =>
          ["running", "queued"].includes(j.state),
        );
        setImports(
          jobs.items.filter(
            (j: any) => j.state === "succeeded" && !j.data_expired,
          ),
        );
        setLoadingImports(pending);
        if (pending) timer = window.setTimeout(update, 3000);
      } catch (e) {
        if (active) {
          setImports([]);
          setLoadingImports(false);
          setError((e as Error).message);
        }
      }
    }
    void update();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [project, list, refreshImports]);
  const inheritedJob = imported || (editPlan && baseline?.import_job);
  useEffect(() => {
    if (
      !inheritedJob ||
      inventory?.backend !== "containerlab" ||
      !inventory.can_manage
    )
      return;
    let live = true;
    setBusy(true);
    request(
      base +
        "/lab-package?design=true&" +
        new URLSearchParams({
          package_job: inheritedJob,
          acknowledge_sensitive_config: "false",
        }),
    )
      .then((v) => {
        if (live) {
          if (editPlan && v.material_sha256 !== baseline.material_sha256)
            throw Error("元の資料を照合できません。再取込した同じ資料を選んでください。");
          edit(null);
          setSelected(v);
          setMessage(
            "取込済みの資料を引き継ぎました。対象機器と生成条件を確認してください。",
          );
        }
      })
      .catch((e) => {
        if (live) {
          setError(e.message);
          setSource("");
          setSelected(null);
        }
      })
      .finally(() => {
        if (live) setBusy(false);
      });
    return () => {
      live = false;
    };
  }, [inheritedJob, inventory?.backend, inventory?.can_manage]);
  function invalidate(clearReview = true) {
    setIssue(undefined);
    inform("");
    epoch.current++;
    if (clearReview) {
      confirmComposition(null);
      reviewUpdate(false);
      planKey.current = "";
    }
    setPassword("");
    setReason("");
    freeze(undefined);
    setResult(null);
    setJob("");
    setCliOpen(false);
    setPlanCli("");
    setMessage("");
  }
  async function sourceDetails() {
    confirmUnverified(false);
    setBusy(true);
    setError("");
    invalidate();
    try {
      const v = await request(
        `${base}/lab-package?design=true&` +
          new URLSearchParams({
            package_job: source,
            acknowledge_sensitive_config: String(ack),
          }),
      );
      if (editPlan && v.material_sha256 !== baseline?.material_sha256)
        throw Error("入力元と異なる資料です。元の資料を選ぶか、ラボ一覧から「収集資料を更新」に進んでください。");
      edit(null);
      setSelected(v);
      if (composition && composition.spec.base.material_id !== v.package_id) {
        setComposition({
          ...composition,
          metadata: { name: composition.metadata.name, revision: 1 },
          spec: {
            ...composition.spec,
            base: { ...composition.spec.base, material_id: v.package_id },
          },
        });
        setMessage(
          "選択した資料で追加構成を再検証してください。既存の公開世代は保持します。",
        );
      }
    } catch (e) {
      setSelected(null);
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function generate(preview = false) {
    setBusy(true);
    setError("");
    if (preview) setPlanCli("");
    else invalidate(false);
    try {
      const selection =
        selected ||
        (await request(
          `${base}/lab-package?design=true&` +
            new URLSearchParams({
              package_job: source,
              acknowledge_sensitive_config: String(ack),
            }),
        ));
      setSelected(selection);
      const input = fixed(
        selected ? design : initialDesign(selection, resetConditions ? null : baseline, image),
      );
      const kinds = resetConditions ? {} : baseline?.profile.topology.kinds || {};
      const send: Request = preview
        ? request
        : (path, body) => labJob(request, path, body as any);
      if (!planKey.current)
        planKey.current = crypto.randomUUID().replaceAll("-", "");
      const value = await send(
        `${base}/${preview ? "lab-plan-cli" : "lab-plan-jobs"}`,
        {
          revision: inventory.revision,
          update_base: baseline?.base ?? null,
          confirm_update: reviewed,
          package_job: source,
          lab_design: {...input,delivery,...(purpose && selected && {reproduction:{...purpose,profile_sha256:profileStamp,
            ...(reproduction && {vlans:Object.fromEntries(Object.values(reproduction.rows).flat().filter(r=>r.target).map(r=>[r.vrf,r.target]))})}}),...(startup && {n9kv_startup: startup})},
          management_selection: management.selection,
          ...(composition
            ? {
                lab_composition: JSON.stringify({
                  ...composition,
                  spec: { ...composition.spec, selected: input.hosts },
                }),
                accept_composition: reviewedComposition?.confirmation ?? null,
              }
            : {}),
          lab_id: lab,
          unverified_confirmation:
            unverified && !selection.external_checksum_verified
              ? source + ":" + selection.archive_sha256
              : null,
          server_id: "local",
          route_id: "direct",
          request_key: planKey.current,
          acknowledge_sensitive_config: ack,
          template_id: templateOrigin?.id || null,
          template_revision: templateOrigin?.revision || null,
          lab_parameters:
            parametersYaml ||
            JSON.stringify({
              api_version: "alred/v1",
              kind: "LabTransformParameters",
              metadata: { name: "web-lab" },
              spec: { management: { ipv4_subnet: effectiveSubnet } },
            }),
          clab_lab_profile: JSON.stringify({
            ...(!resetConditions && baseline?.profile),
            topology: {
              kinds: {
                ...kinds,
                cisco_n9kv: { ...kinds.cisco_n9kv, image },
                linux: { image: linuxImage },
                ...(kindImage ? { "k8s-kind": { image: kindImage } } : {}),
              },
            },
          }),
          fabrics:
            fabricsYaml ||
            JSON.stringify({
              schema_version: 1,
              infrastructure_detection: { [infra]: {} },
              fabric_detection: { service: {} },
              fabric_instances: {
                [fabric]: {
                  infrastructure: infra,
                  fabric_type: "service",
                  members: input.hosts,
                },
              },
            }),
        },
      );
      if (preview) setPlanCli(value.cli);
      else {
        if (management.selection) management.reloadReservations();
        freeze({scope:choice.scope,target:destination??choice.target});
        setJob(value.id);
        planKey.current = "";
        setRunning(true);
      }
    } catch (e) {
      setError((e as Error).message);
      if (!preview && composition) setIssue({ message: (e as Error).message });
    } finally {
      setBusy(false);
    }
  }
  const [publicationVersion, refreshList] = useState(0);
  async function manage(action: "initialize" | "publish") {
    setBusy(true);
    setError("");
    try {
      await change(
        `${base}/${action}`,
        {
          revision: inventory.revision,
          current_password: password,
          reason,
          ...(action === "initialize"
            ? { backend: "containerlab" }
            : { plan_id: result.data.plan_id }),
        },
        inventory.revision,
      );
      const saved = await load();
      if (list && action === "publish" && saved.current === result.data.plan_id) {
        refreshList(v => v + 1);
        setResult({ ...result, canPublish: false, runtime: true });
      }
      setMessage(
        action === "initialize"
          ? "Containerlab Project を初期化しました。"
          : "Lab の台帳を公開しました。Containerlab は起動していません。",
      );
      return saved;
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPassword("");
      setReason("");
      setBusy(false);
    }
  }
  const locked = busy || running || (!!editPlan && !baseline);
  const draftUrl = base + "/lab-generation-draft";
  const [saved, setSaved] = useState<{version:number; lab_id?:string; updated?:number; stale?:boolean}>();
  const [notice, inform] = useState("");
  const [revision, refreshDraft] = useState(0);
  const [restored, remount] = useState<{id:number; limits:Record<string,number>}>();
  const resumed = React.useRef(false);
  const review = React.useRef<HTMLElement>(null);
  useEffect(() => {
    if (result && list && !result.runtime) review.current?.focus();
  },[result,list]);
  useEffect(() => {
    if (additions || inventory?.backend !== "containerlab" || !inventory.can_manage || inventory.pending) return;
    let active = true;
    setSaved(undefined);
    request(draftUrl).then(v=>{if(active)setSaved(v)})
      .catch(e=>{if(active)inform(e.message)});
    return ()=>{active=false};
  },[draftUrl,inventory?.current,inventory?.can_manage,inventory?.backend,inventory?.pending,revision,additions]);
  async function generationDraft(action:"save"|"load") {
    if (!saved || locked) return;
    setBusy(true);
    inform("");
    try {
      const inputs = action==="save" ? {
        package_job:source, archive_sha256:selected.archive_sha256, lab_id:lab,
        base:baseline?.base??null, subnet, network:management.draft,
        choice:destination ? {scope:choice.scope} : choice,
        hosts:design.hosts, manual:design.manual, overrides:design.overrides, limits,
        reproduction:purpose, image, linux:linuxImage, kind:kindImage, delivery, n9kv_startup: startup, fabric, infra,
        fabrics_yaml:fabricsYaml, parameters:parametersYaml,
        template:templateOrigin ? {id:templateOrigin.id,revision:templateOrigin.revision}:null,
        composition:composition ? {...composition,spec:{...composition.spec,selected:design.hosts}}:null,
      } : undefined;
      const v = await request(draftUrl,{action,inputs,version:saved.version,
        revision:inventory.revision,acknowledge_sensitive_config:ack});
      if (action==="save") {
        setSaved(v);
        inform("生成条件を保存しました。ラボ一覧から編集を再開できます。");
        return;
      }
      const d = v.inputs;
      const pkg = await request(base + "/lab-package?design=true&" + new URLSearchParams({
        package_job:d.package_job,acknowledge_sensitive_config:String(ack),
      }));
      if (pkg.archive_sha256 !== d.archive_sha256 || (baseline?.base??null)!==d.base)
        throw Error("資料または台帳が変わりました。再確認してください。");
      invalidate();
      setError("");
      confirmUnverified(false);
      setSource(d.package_job); setSelected(pkg); setLab(d.lab_id); setSubnet(d.subnet);
      setImage(d.image); setLinuxImage(d.linux); setKindImage(d.kind);
      setFabric(d.fabric); setInfra(d.infra); setFabricsYaml(d.fabrics_yaml);
      setParametersYaml(d.parameters); setTemplateOrigin(d.template); setPreviousParameters("");
      setPurpose(d.reproduction??undefined);setReview(undefined);
      setStartup(d.n9kv_startup ?? null);
      setTemplateChoice(""); setDelivery(d.delivery); setComposition(d.composition);
      edit({...initialDesign(pkg,baseline,d.image),hosts:d.hosts,manual:d.manual,overrides:d.overrides});
      choose(d.choice); management.restore(d.lab_id,d.network);
      remount(old=>({id:(old?.id??0)+1,limits:d.limits}));
      inform("下書きを読み込みました。現在の登録値と予約を確認し、生成条件を見直してください。");
    } catch(e) {
      inform((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  useEffect(()=>{
    if (resumeDraft && !resumed.current && saved?.version && !saved.stale &&
        !list && !locked && (!updating || baseline)) {
      resumed.current=true;
      void generationDraft("load");
    }
  },[resumeDraft,saved,list,locked,updating,baseline]);
  const text = (
    id: string,
    label: string,
    value: string,
    set: (v: string) => void,
  ) => (
    <FormGroup label={label} fieldId={`lab-${id}`}>
      <TextInput
        id={`lab-${id}`}
        value={value}
        isDisabled={locked || (id === "id" && updating)}
        onChange={(_, v) => {
          invalidate();
          set(v);
        }}
      />
    </FormGroup>
  );
  const combine=!placementLimit(result?.data)&&intent?.scope==="start"&&!!intent.target&&inventory?.current!==result?.data?.plan_id;
  const publishBlocked=!result||!inventory||locked ||
                    !password ||
                    !reason.trim() ||
                    result.canPublish === false ||
                    !!baseline?.update_reason ||
                    (inventory.current !== result.data.base &&
                      !inventory.pending) ||
                    inventory.current === result.data.plan_id;
  const confirmation = (
    <>
      <FormGroup label="現在のパスワード" fieldId="lab-confirm-password">
        <TextInput
          id="lab-confirm-password"
          type="password"
          autoComplete="current-password"
          value={password}
          isDisabled={locked}
          onChange={(_, v) => setPassword(v)}
        />
      </FormGroup>
      <FormGroup label="変更理由" fieldId="lab-confirm-reason">
        <TextInput
          id="lab-confirm-reason"
          value={reason}
          isDisabled={locked}
          onChange={(_, v) => setReason(v)}
        />
      </FormGroup>
    </>
  );
  const draftPanel = inventory?.backend==="containerlab" && inventory.can_manage && !inventory.pending && !additions && (!!saved?.version || notice || (!list && !saved)) && (
            <section aria-label="生成条件の下書き">
              {saved?.version ? <p>自分の下書き　{saved.lab_id} ／ {new Date(saved.updated!*1000).toLocaleString()}
                {saved.stale && "　台帳または Project の版が変わったため再開できません。"}
              </p> : null}
              {!!saved?.version && !saved.stale && <Button variant="secondary"
                isDisabled={locked || (updating&&!baseline)}
                onClick={()=>list?open({page:"lab-project",project,resumeDraft:true}):generationDraft("load")}>
                {list?"下書きの編集を再開":"下書きで入力を置き換える"}
              </Button>}
              <Button variant="link" isDisabled={locked} onClick={()=>{inform("");refreshDraft(n=>n+1)}}>下書きの保存状態を再取得</Button>
              <p role="status">{notice}</p>
            </section>
          );
  return (
    <section>
      {list ? (
        <VirtualLabs
          progressVersion={progressVersion}
          key={project + "/" + publicationVersion}
          activePlan={result?.data.plan_id}
          locked={locked}
          closePlan={() => { invalidate(); setError(""); }}
          resetEditor={() => {
            invalidate();
            setBusy(false);
            setError("");
            setMessage("");
            setInventory(null);
            setSaved(undefined);
            reloadInventory(n=>n+1);
          }}
          draftPanel={draftPanel}
          inspect={inspect}
          project={project}
          request={request}
          select={select}
          create={openProjects}
          inputs={inputs}
          createLab={createLab}
          revision={inventory?.current || ""}
          openPlan={async (p, runtime, resume) => {
            invalidate();
            const ticket = epoch.current;
            setError("");
            setPassword("");
            setReason("");
            setBusy(true);
            try {
              const v = await request(base + "/lab-plan?plan_id=" + p.plan_id);
              if (ticket === epoch.current)
                setResult({ ...v, canPublish: p.publishable, runtime, resume });
            } catch (e) {
              if (ticket === epoch.current) setError((e as Error).message);
            } finally {
              if (ticket === epoch.current) setBusy(false);
            }
          }}
        />
      ) : (
        <>
          <Title headingLevel="h1">
            {additions ? "Containerlab：追加構成" : "Containerlab：入力・生成"}
          </Title>
          {additions && (
            <p>
              公開世代に使った資料を選択して、生成予定図で編集します。元の取込が期限切れの場合は同じ資料を再度取り込んでください。
            </p>
          )}
          <LabSteps current={result ? 4 : 3} />
          <p>
            取り込んだ資料から生成する機器を選び、管理 IP
            と必要なリソースを確認します。④ で差分を確認して台帳を公開します。
          </p>
        </>
      )}
      {error && <Alert isInline variant="danger" title={error} />}
      {message && <Alert isInline variant="success" title={message} />}
      {!list && !project && (
        <>
          <p>
            Lab 用の Project
            を選択してください。「ラボを作成」から資料を選び、受取先を準備できます。
          </p>
          <Button onClick={createLab}>ラボを作成</Button>
          {admin && (
            <Button variant="link" onClick={openProjects}>
              Project 管理を開く
            </Button>
          )}
        </>
      )}
      {!list && inventory?.current && (
        <div className="lab-actions">
          <Button
            variant="secondary"
            onClick={() => open({ page: "lab-list", project })}
          >
            ラボ一覧で複製・点検へ
          </Button>
          <span>点検には稼働先の照合・公開が必要です。</span>
        </div>
      )}
      {!list && inventory && !inventory.can_manage && (
        <Alert
          isInline
          variant="warning"
          title="Lab Project 全体のオーナー権限が必要です。"
        />
      )}
      {!list && inventory?.can_manage && !inventory.initialized && (
        <Form onSubmit={(e) => e.preventDefault()}>
          <p>
            選択した空の Project を Containerlab 用に初期化します。環境は lab
            が必要です。既存の通常 Project は変換しません。
          </p>
          {confirmation}
          <Button
            isDisabled={
              locked ||
              !password ||
              !reason.trim() ||
              inventory.environment !== "lab"
            }
            onClick={() => manage("initialize")}
          >
            Containerlab Project として初期化
          </Button>
        </Form>
      )}
      {!list &&
        inventory?.initialized &&
        inventory.can_manage &&
        inventory.backend !== "containerlab" && (
          <>
            <Alert
              isInline
              variant="warning"
              title="この Project は通常の台帳です。新しい空の Lab Project を作成してください。"
            />
            <Button onClick={createLab}>ラボを作成</Button>
            {admin && (
              <Button variant="link" onClick={openProjects}>
                Project 管理を開く
              </Button>
            )}
          </>
        )}
      {inventory?.backend === "containerlab" && inventory.can_manage && (
        <>
          {!list && !editPlan && draftPanel}
          {editPlan && baseline && <section className="usage-panel" style={{overflowWrap:"anywhere"}}>
            {restore && <Alert isInline variant="info" title="過去の公開世代から復元計画を作成">
              元の入力を現行の生成処理で再検証します。現在の予約と台帳との差分を確認してください。ゲストの内部状態は復元しません。
            </Alert>}
            <h2>{resetConditions ? "生成条件を初期化" : regenerate ? "最新仕様で再生成" : "構成を編集"}　{baseline.lab_id}</h2>
            <p>入力元の世代　{baseline.generation} ／ 公開基準　{baseline.base || "未公開"}</p>
            <p>生成仕様　{baseline.render_revision ?? "判定不能（旧世代）"} → {baseline.current_render_revision}　
              {resetConditions ? "元資料・Lab ID・Fabric と管理網の照合条件を維持し、変換設定と追加構成を初期値に戻しました。既存機器を減らす場合は、ラボ一覧で削除してから再作成してください。" : regenerate ? "前回の入力を現行の生成処理で確認します。" : "元の設定を復元しました。変更する項目を編集してください。"}</p>
            <p>{selected ? "下の「更新条件の確認」で内容を確認し、新しい生成計画を作成してください。" :
                "元の資料を照合します。取得できない場合は同じ資料を取り込み、機器を確認してください。"}
              公開、転送、起動は自動で行いません。</p>
            {saved?.version && <p>別途保存されている下書きは、明示的に上書きするまで残ります。</p>}
            <Button variant="link" onClick={()=>open({page:"lab-list",project})}>ラボ一覧に戻る</Button>
          </section>}
          {!list && (
            <>
              <Alert
                isInline
                variant="info"
                title="台帳を公開してもラボは起動しません"
              >
                起動前確認後に管理者が画面または端末でラボを起動し、稼働先を照合して「確認した稼働先を公開」を実行すると、収集や正常性確認に進めます。
                <details>
                  <summary>転送先と Linux・kind の対応範囲</summary>
                  生成条件の「構成を編集」と生成後の「サーバー・クラスタ」で
                  Linux サーバーや kind クラスタを追加できます。ローカルまたは
                  SSH 接続先の実行サーバーに転送し、稼働状況を確認できます。kind
                  の管理起動には検証済みの専用実行先が必要です。kind クラスタ内部のノードは機器操作の対象外です。
                </details>
              </Alert>
              <Form onSubmit={(e) => e.preventDefault()}>
                <Title headingLevel="h2">生成元と実行先</Title>
                <FormGroup
                  label="import 済み Evidence Package"
                  fieldId="lab-package"
                >
                  <FormSelect
                    id="lab-package"
                    value={source}
                    isDisabled={locked}
                    onChange={(_, v) => {
                      invalidate();
                      setMessage("");
                      setError("");
                      setSource(v);
                      remount(undefined);
                      inform("");
                      setComposition(resetConditions ? null : baseline?.composition || null);
                      setAck(false);
                      confirmUnverified(false);
                      edit(null);
                      setSelected(null);
                    }}
                  >
                    <FormSelectOption value="" label="選択してください" />
                    {source === inheritedJob &&
                      source &&
                      !imports.some((j) => j.id === source) && (
                        <FormSelectOption
                          value={source}
                          label={source + " ／ 引継ぎ資料"}
                        />
                      )}
                    {imports.map((j) => (
                      <FormSelectOption
                        key={j.id}
                        value={j.id}
                        label={`${j.id} / ${j.updated_at || j.created_at || "取得済み"}`}
                      />
                    ))}
                  </FormSelect>
                </FormGroup>
                {loadingImports && (
                  <p role="status">
                    取込中です。完了した資料を一覧に追加します。
                  </p>
                )}
                <Button
                  variant="link"
                  isDisabled={locked}
                  onClick={() => refresh((n) => n + 1)}
                >
                  取込一覧を更新
                </Button>
                <Button
                  variant="link"
                  isDisabled={locked}
                  onClick={openImports}
                >
                  Evidence Package をアップロード・インポート
                </Button>
                <Checkbox
                  id="lab-sensitive"
                  label="機密 Config を含む Package の利用を確認した"
                  isDisabled={locked}
                  isChecked={ack}
                  onChange={(_, v) => {
                    invalidate();
                    setAck(v);
                    confirmUnverified(false);
                    edit(null);
                    setSelected(null);
                  }}
                />
                <Button
                  variant="secondary"
                  isDisabled={locked || !source}
                  onClick={sourceDetails}
                >
                  Package の機器を確認
                </Button>
                {selected && (
                  <p>
                    Package: {selected.package_id} ／{" "}
                    {selected.hostnames.length} 台：
                    {selected.hostnames.join(", ")}
                    <br />
                    Config は全台分を確認済みです。結線の補完に使う LLDP ログ：
                    {selected.lldp_hosts.join(", ") ||
                      "なし（Config で生成可能）"}
                  </p>
                )}
                {selected && (
                  <div style={{ overflowWrap: "anywhere" }}>
                    <p>
                      取込 ID：{source} ／ archive SHA-256：
                      {selected.archive_sha256}
                    </p>
                    {selected.external_checksum_verified ? (
                      <p>外部 checksum 照合済み</p>
                    ) : (
                      <Checkbox
                        id="lab-unverified"
                        isChecked={unverified}
                        isDisabled={locked}
                        label="外部未照合です。上記の取込 ID と SHA-256 を確認し、この資料を使います"
                        onChange={(_, value) => {
                          invalidate();
                          confirmUnverified(value);
                        }}
                      />
                    )}
                  </div>
                )}
                {selected?.diagram && (
                  <LabSizing
                    reportRequired={setRequired}
                    reportLimits={setLimits}
                    reportEstimate={setEstimate}
                    composition={composition}
                    key={selected.archive_sha256+':'+restored?.id}
                    initialLimits={restored?.limits}
                    base={base}
                    source={selected}
                    request={request}
                    design={design}
                    change={(v) => {
                      invalidate();
                      edit(v);
                    }}
                    baseline={baseline}
                    locked={locked || (updating && !baseline)}
                    fabric={fabricsYaml ? "" : fabric}
                  />
                )}
                {text("id", "Lab ID", lab, setLab)}
                {selected?.diagram && (
                  <LabComposition projectName={projects.find(p=>p.id===project)?.name??""} lab={lab}
                    imageDefaults={{
                      linux: linuxImage,
                      "k8s-kind": kindImage || legacy["k8s-kind"],
                      arista_ceos: selected?.image_defaults?.values.arista_ceos,
                      legacyLinux: legacy.linux,
                      legacyKind: legacy["k8s-kind"],
                    }}
                    readImages={(image_profile, nodes) =>
                      request(base + "/lab-image-profile", {
                        image_profile,
                        nodes,
                      })
                    }
                    estimate={estimate}
                    issue={issue}
                    plan={
                      result?.data?.generation_id
                        ? { ...result.data, base, request }
                        : undefined
                    }
                    candidateScope={JSON.stringify([
                      base,
                      inventory.revision,
                      source,
                      ack,
                      unverified,
                    ])}
                    limits={limits}
                    parameters={
                      parametersYaml ||
                      JSON.stringify({
                        spec: { management: { ipv4_subnet: effectiveSubnet } },
                      })
                    }
                    key={selected.archive_sha256 + "-" + lab+":"+restored?.id}
                    source={selected}
                    hosts={design.hosts}
                    fabric={fabric}
                    baseline={baseline}
                    value={composition}
                    autoOpen={!!additions && (!updating || !!baseline)}
                    disabled={locked || !lab || !design.hosts.length}
                    change={(next) => {
                      invalidate();
                      if (
                        next &&
                        next.spec.selected.join() !== design.hosts.join()
                      )
                        edit({ ...design, hosts: next.spec.selected });
                      setComposition(next);
                    }}
                    review={reviewedComposition}
                    send={(input, attachments) =>
                      request(
                        base +
                          (attachments === "device"
                            ? "/lab-composition-device"
                            : attachments
                              ? "/lab-composition-attachments"
                              : "/lab-composition-draft"),
                        {
                          revision: inventory.revision,
                          lab_id: lab,
                          package_job: source,
                          acknowledge_sensitive_config: ack,
                          unverified_confirmation:
                            unverified && !selected.external_checksum_verified
                              ? source + ":" + selected.archive_sha256
                              : null,
                          ...input,
                        },
                      )
                    }
                  />
                )}
                <Title headingLevel="h2">Lab 変換設定</Title>
                <Button
                  variant="secondary"
                  isDisabled={locked}
                  onClick={async () => {
                    try {
                      const v = await request(`${base}/lab-templates`);
                      setTemplates(v);
                      setTemplateChoice(v.default_id || "");
                    } catch (e: any) {
                      setError(e.message);
                    }
                  }}
                >
                  利用可能な変換テンプレートを取得
                </Button>
                {templates && (
                  <>
                    <FormGroup
                      label="変換テンプレート"
                      fieldId="lab-template-choice"
                    >
                      <FormSelect
                        id="lab-template-choice"
                        value={templateChoice}
                        isDisabled={locked}
                        onChange={(_, v) => setTemplateChoice(v)}
                      >
                        <FormSelectOption value="" label="選択してください" />
                        {templates.items.map((v: any) => (
                          <FormSelectOption
                            key={v.id}
                            value={v.id}
                            label={`${v.id} / revision ${v.revision}${v.id === templates.default_id ? "（既定）" : ""}`}
                          />
                        ))}
                      </FormSelect>
                    </FormGroup>
                    {!templates.items.length && (
                      <p>
                        この Project
                        で利用可能なローカル実行サーバーのテンプレートはありません。下で個別設定を入力できます。
                      </p>
                    )}
                    <Button
                      isDisabled={locked || !templateChoice}
                      onClick={() => {
                        const v = templates.items.find(
                          (v: any) => v.id === templateChoice,
                        );
                        if (v) {
                          invalidate();
                          setPreviousParameters(
                            parametersYaml ||
                              JSON.stringify(
                                {
                                  spec: { management: { ipv4_subnet: subnet } },
                                },
                                null,
                                2,
                              ),
                          );
                          setParametersYaml(v.document);
                          setTemplateOrigin(v);
                        }
                      }}
                    >
                      テンプレートを下書きへ適用
                    </Button>
                  </>
                )}
                {previousParameters && (
                  <details>
                    <summary>適用前の変換設定を確認</summary>
                    <pre
                      style={{
                        whiteSpace: "pre-wrap",
                        overflowWrap: "anywhere",
                      }}
                    >
                      {previousParameters}
                    </pre>
                  </details>
                )}
                {templateOrigin && (
                  <p>
                    適用元: local / {templateOrigin.id} / revision{" "}
                    {templateOrigin.revision}。下書きへのコピーです。既存 Lab
                    へは未適用です。
                  </p>
                )}
                {management.view}
                <StartupOptions count={n9kvCount} value={startup} disabled={locked}
                  change={next=>{invalidate();setStartup(next)}}/>
                <LabReproduction options={purpose} observed={observed} locked={locked} review={reproduction} check={previewReproduction}
                  change={v=>{invalidate();setPurpose(v);setReview(undefined)}}/>
                <CapabilitySummary profile={selected?.image_defaults?.profiles?.[image]}/>
                <DeliveryOptions value={delivery} disabled={locked} external={management.external || !!management.selection || /\bexternal\b/.test(parametersYaml)}
                  change={next=>{invalidate();setDelivery(next)}}/>
                {!management.external && !parametersYaml &&
                  text("subnet", "Lab 管理 IPv4 subnet", subnet, setSubnet)}
                <FormGroup
                  label="Lab 変換設定 YAML（空欄は簡易入力）"
                  fieldId="lab-parameters-yaml"
                >
                  <TextArea
                    id="lab-parameters-yaml"
                    rows={10}
                    value={parametersYaml}
                    isDisabled={locked}
                    onChange={(_, v) => {
                      invalidate();
                      setParametersYaml(v);
                      if (!v) setTemplateOrigin(null);
                    }}
                  />
                </FormGroup>
                {!management.external && parametersYaml && (
                  <SubnetPreview key={base + parametersYaml} request={request} base={base} yaml={parametersYaml} locked={locked} />
                )}
                {!updating && selected && <p>新規ラボの初期値　{[["cisco_n9kv", "N9Kv"], ["linux", "Linux"], ["k8s-kind", "kind"]].map(([key,label]) =>
                  label + "（" + (selected.image_defaults.sources[key] || (initial[key] ? "従来の既定値" : "要入力")) + "）").join(" ／ ")}。個別に変更できます。</p>}
                {text(
                  "image",
                  "NX-OS Image（repository:tag）",
                  image,
                  setImage,
                )}
                {text(
                  "linux-image",
                  "Linux Image（repository:tag または digest）",
                  linuxImage,
                  setLinuxImage,
                )}
                {text(
                  "kind-image",
                  "Kubernetes / kind Image（repository:tag または digest）",
                  kindImage,
                  setKindImage,
                )}
                {admin&&choice.scope==="generate"&&<RequiredImages {...imageInputs}/>}
                <Title headingLevel="h2">Lab の Fabric 所属</Title>
                <p>
                  簡易入力では Package の全機器を 1 つの Fabric
                  に配置します。複数 Fabric は詳細定義を指定してください。管理
                  IP は生成時に割り当て、更新時は既存の割当を維持します。
                </p>
                {!updating && text("infra", "Lab 基盤 ID", infra, setInfra)}
                {!updating &&
                  text("fabric", "Lab Fabric ID", fabric, setFabric)}
                <details>
                  <summary>複数 Fabric・詳細定義（fabrics.yaml）</summary>
                  <FormGroup
                    label="Lab Fabric 定義 YAML（空欄は簡易入力を使用）"
                    fieldId="lab-fabrics-yaml"
                  >
                    <TextArea
                      id="lab-fabrics-yaml"
                      rows={10}
                      value={fabricsYaml}
                      isDisabled={locked}
                      onChange={(_, v) => {
                        invalidate();
                        setFabricsYaml(v);
                      }}
                    />
                  </FormGroup>
                </details>
                {updating && !baseline && (
                  <p role="status">
                    現行台帳の設定を確認できるまで更新を保留します。
                  </p>
                )}
                {baseline && (
                  <section
                    aria-label="更新条件の確認"
                    style={{ overflowWrap: "anywhere" }}
                  >
                    <Title headingLevel="h2">{editPlan ? "更新条件の確認" : "現行台帳からの更新"}</Title>
                    <p>
                      基準計画 {baseline.base || "未公開"} ／ 世代 {baseline.generation} ／
                      管理網 {baseline.subnet}
                    </p>
                    {resetConditions ? <p>追加構成と端点定義は空から開始します。削除予定を確認し、必要な端点を追加してください。</p> : <p>
                      引き継ぐ端点定義　Linux {baseline.endpoints.linux || 0} 件
                      ／ kind {baseline.endpoints.kind || 0}{" "}
                      件。接続先を再検証します。
                    </p>}
                    {baseline.management_policy && <p>
                      入力元の external-access　{String(baseline.management_policy.enabled)}（管理網の版 {baseline.management_policy.revision}）
                      {baseline.management_policy.legacy && "（旧登録・未設定）"}
                      {profile && <> → 今回　{String(profile.external_access === true)}（版 {profile.revision}）</>}
                      {admin && openServerSetting && profile && <Button variant="link" onClick={() => openServerSetting(profile.server, "network")}>
                        管理ネットワークを確認
                      </Button>}
                    </p>}
                    {baseline.update_reason && (
                      <Alert
                        variant="warning"
                        isInline
                        title={
                          baseline.update_reason + " 差分の確認のみ可能です。"
                        }
                      />
                    )}
                    <details>
                      <summary>
                        現在の割当・変換条件・Image・Fabric を確認
                      </summary>
                      <ul>
                        {existing.map((n) => (
                          <li key={n}>
                            {n}　{baseline.hosts[n].ip}　
                            {baseline.hosts[n].fabrics.join("、")}
                          </li>
                        ))}
                      </ul>
                      <pre style={{ whiteSpace: "pre-wrap" }}>
                        {[
                          baseline.lab_parameters,
                          JSON.stringify(baseline.profile, null, 2),
                          baseline.fabrics,
                        ].join("\n")}
                      </pre>
                    </details>
                    <p>
                      変更項目　
                      {[
                        baseline.material_sha256 !== selected?.material_sha256 && "収集資料",
                        profile && profile.revision !== baseline.management_policy?.revision && "管理網の登録版",
                        profile && (profile.external_access === true) !== !!baseline.management_policy?.enabled && "外部通信の自動許可",
                        (startup?.batch !== baseline.design?.n9kv_startup?.batch ||
                          startup?.minutes !== baseline.design?.n9kv_startup?.minutes) && "N9Kv の起動タイミング",
                        (Object.keys(delivery) as (keyof typeof delivery)[]).some(key=>delivery[key] !== (baseline.design?.delivery ?? legacyDelivery)[key]) && "Config 投入・初期認証",
                        parametersYaml !== baseline.lab_parameters &&
                          "変換条件",
                        fabricsYaml !== baseline.fabrics && "Fabric",
                        image !==
                          baseline.profile.topology.kinds.cisco_n9kv.image &&
                          "NX-OS Image",
                        linuxImage !==
                          (baseline.profile.topology.kinds.linux?.image ||
                            linuxDefault) && "Linux Image",
                        kindImage !==
                          (baseline.profile.topology.kinds["k8s-kind"]?.image ||
                            "") && "kind Image",
                      ]
                        .filter(Boolean)
                        .join("、") || "なし"}
                    </p>
                    {missing.length > 0 && (
                      <Alert
                        variant="warning"
                        isInline
                        title={
                          "更新保留。既存機器が不足しています。" +
                          missing.join("、")
                        }
                      />
                    )}
                    {added.length > 0 && (
                      <p>
                        追加機器　{added.join("、")}
                        。詳細定義で所属を指定し、計画で管理 IP
                        を確認してください。
                      </p>
                    )}
                    <Checkbox
                      id="lab-update-confirm"
                      label="引き継ぐ設定と機器の変更・所属を確認しました"
                      isDisabled={locked || !selected || !!missing.length}
                      isChecked={reviewed}
                      onChange={(_, v) => {
                        invalidate();
                        reviewUpdate(v);
                      }}
                    />
                  </section>
                )}
                {selected && !additions && <div>
                  <p>この Project に自分の生成条件を 1 件保存できます。未確定の編集・認証情報・承認は保存しません。IP の予約や転送は行いません。</p>
                  <Button variant="secondary" isDisabled={!saved || locked || invalidStartup || (updating&&!baseline) ||
                    (management.external && !management.draft)}
                    onClick={()=>generationDraft("save")}>
                    {saved?.version ? "生成条件の下書きを上書き（"+saved.lab_id+"）" : "生成条件を下書き保存"}
                  </Button>
                  {notice && <div>{notice}</div>}
                </div>}
                {selected && <LabBuild key={project} request={request} project={project} lab={lab} choice={choice} hasKind={hasKind} kindLimits={kindLimits}
                  kindAccess={composition?.spec.kind_options?.access}
                  setKindAccess={access=>{if(composition?.spec.kind_options){invalidate();setComposition({...composition,spec:{...composition.spec,kind_options:{...composition.spec.kind_options,access}}})}}}
                  externalLinux={externalLinux} externalKind={hasKind && externalManagement}
                  change={c=>{invalidate();choose(c)}} locked={locked} fixed={destination} ready={setReady}
                  refreshNetwork={management.reloadReservations} required={selected.diagram?required:undefined} images={imageInputs}
                  needsKvm={!!design.hosts.length||!!composition?.spec.nodes.some(n=>n.kind==="cisco_n9kv")}
                  management={missingManagement?"管理 IP を確認してください":profile?profile.network+" ／ 固定 IP "+Object.keys(management.selection!.assignments).length+" 台分":"隔離管理網 "+(parametersYaml?"YAML 指定":effectiveSubnet)}/>}
                <Button
                  isLoading={busy}
                  isDisabled={
                    locked ||
                    (choice.scope!=="generate"&&!ready) ||
                    ((kindLimits.length > 0 || externalLinux) && choice.scope === "start") ||
                    invalid ||
                    missingManagement ||
                    updateBlocked ||
                    !selected ||
                    (!selected.external_checksum_verified && !unverified) ||
                    !lab ||
                    !image ||
                    !linuxImage.trim() ||
                    (!kindImage &&
                      (!baseline ||
                        !!baseline.profile.topology.kinds["k8s-kind"])) ||
                    (!fabricsYaml && (!infra || !fabric))
                  }
                  onClick={() => generate()}
                >
                  {composition && !reviewedComposition
                    ? "追加構成を検証"
                    : regenerate ? "最新仕様で生成して差分を確認" : "Lab の生成計画を作成"}
                </Button>
                <Button
                  variant="link"
                  isDisabled={
                    locked ||
                    invalid ||
                    missingManagement ||
                    updateBlocked ||
                    !source ||
                    (selected &&
                      !selected.external_checksum_verified &&
                      !unverified) ||
                    !lab ||
                    !image ||
                    !linuxImage.trim() ||
                    (!kindImage &&
                      (!baseline ||
                        !!baseline.profile.topology.kinds["k8s-kind"])) ||
                    (!fabricsYaml && (!infra || !fabric))
                  }
                  onClick={() => generate(true)}
                >
                  同等の CLI
                </Button>
                {planCli && (
                  <>
                    <p>
                      サーバー上で実行するコマンドです。専用の入力ディレクトリを作成し、生成計画まで実行します。台帳公開・起動は実行しません。
                    </p>
                    <CliCode code={planCli} label="Lab 生成計画の CLI" />
                  </>
                )}
              </Form>
            </>
          )}
          {job && (
            <Execution
              report={composition ? setIssue : undefined}
              key={job}
              id={job}
              request={request}
              completed={(value) => {
                if (value.data?.confirmation) {
                  confirmComposition(value.data);
                  setJob("");
                  setMessage(
                    "追加構成を確認しました。合計と結線を確認して生成計画を作成してください。",
                  );
                } else setResult(value);
              }}
              running={setRunning}
              suspended={busy}
            />
          )}
          {result && (
            <section ref={review} tabIndex={-1}>
              {!list && <Alert isInline variant="success" title="生成計画を保存しました">
                <div>ここで終了できます。転送や起動は行いません。「ラボ一覧」でこの Project の計画履歴から再開できます。{management.external && "管理 IP の予約は残ります。"}</div>
                <Button variant="secondary" isDisabled={locked} onClick={()=>open({page:"lab-list",project})}>保存して終了（ラボ一覧へ）</Button>
              </Alert>}
              <Title headingLevel="h2">生成結果・変更差分</Title>
              {list && result.canPublish && !result.runtime && (
                <div className="lab-actions">
                  <strong>{result.data.lab_id} の生成内容と公開先を確認してください。</strong>
                  <Button variant="secondary" onClick={() => document.getElementById("lab-confirm-password")?.focus()}>
                    台帳公開の入力欄へ
                  </Button>
                </div>
              )}
              <p>
                計画 ID: {result.data.plan_id} ／生成世代:{" "}
                {result.data.generation_id}。台帳公開と runtime
                の稼働状態は別です。
              </p>
              <BuildOutline plan={result.data.build} />
              {result.data.bundle_unavailable && (
                <p>{result.data.bundle_unavailable}</p>
              )}
              {result.files
                .filter((f: any) => f.path === "lab-runtime.tar.gz")
                .map((f: any) => (
                  <Button
                    key={f.id}
                    variant="secondary"
                    onClick={() =>
                      downloadFile(
                        request,
                        `jobs/${job}/artifacts/${f.id}`,
                      ).catch((e) => setError(e.message))
                    }
                  >
                    topology・startup Config 一式を取得（tar.gz）
                  </Button>
                ))}
              <p>
                実行 bundle の取得だけでは転送・起動しません。起動先の
                Image・資源・既存 Lab への影響は別途確認が必要です。
              </p>
              <GenerationReview key={result.data.plan_id} data={result.data} request={request} base={base}>
              {result.data.package_sha256 && (
                <p style={{ overflowWrap: "anywhere" }}>
                  入力 Manifest SHA-256　{result.data.package_sha256}
                </p>
              )}
              {result.data.warnings.map((w: string) => (
                <Alert key={w} isInline variant="warning" title={w} />
              ))}
              <div style={{ overflowX: "auto" }}>
                <table
                  className="pf-v6-c-table pf-m-compact"
                  aria-label="Lab 生成機器一覧"
                >
                  <thead>
                    <tr>
                      <th>機器</th>
                      <th>元の管理 IP</th>
                      <th>Lab 管理 IP</th>
                      <th>Fabric</th>
                    </tr>
                  </thead>
                  <tbody>
                    {result.data.rows.map((r: any) => (
                      <tr key={r.hostname}>
                        <td>{r.hostname}</td>
                        <td>
                          {result.data.source_management?.[r.hostname] ||
                            "未記録"}
                        </td>
                        <td>{r.ip}</td>
                        <td>{r.fabric_ids.join(", ")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p>
                結線：追加 {result.data.diff.links.added.length} ／削除{" "}
                {result.data.diff.links.removed.length} ／変更なし{" "}
                {result.data.diff.links.unchanged}
              </p>
              {result.data.diff.materials && (
                <MaterialResult data={result.data.diff.materials} />
              )}
              </GenerationReview>
              <Button variant="link" onClick={() => setCliOpen(!cliOpen)}>
                差分確認・公開の CLI
              </Button>
              {cliOpen && (
                <CliCode
                  code={result.cli}
                  label="Lab 計画の差分確認・台帳公開"
                />
              )}
              <Form onSubmit={(e) => e.preventDefault()}>
                <p style={{ overflowWrap: "anywhere" }}>
                  公開先：{projects.find((p) => p.id === project)?.name}（
                  {project}）／ Lab ID：{result.data.lab_id} ／ 基準台帳：
                  {result.data.base || "未公開"} ／ 計画 ID：
                  {result.data.plan_id} ／ 生成世代：{result.data.generation_id}
                </p>
                {confirmation}
                <Button
                  isDisabled={publishBlocked}
                  variant={combine?"secondary":"primary"}
                  onClick={() => manage("publish")}
                >
                  {combine?"台帳だけを公開":"確認した Lab 台帳を公開"}
                </Button>
                {combine&&<p>続けて配置するには、ここで本人確認と変更理由を入力し、下の転送先を確認してください。対話式の SSH 認証が必要な場合は台帳だけを公開し、次に転送します。起動は別の承認が必要です。</p>}
              </Form>
              <LabTransfer
                key={JSON.stringify([project,result.data.generation_id,!!result.runtime])}
                showHistory={result.runtime}
                resumeLaunch={result.resume}
                refreshProgress={list ? refreshProgress : undefined}
                target={intent?.target}
                startGoal={intent?.scope==="start"}
                planId={result.data.plan_id}
                plan={result.data}
                publication={combine?{blocked:publishBlocked,save:()=>manage("publish")}:undefined}
                project={project}
                lab={result.data.lab_id}
                generation={result.data.generation_id}
                request={request}
              />

            </section>
          )}
        </>
      )}
    </section>
  );
}

function BuildOutline({plan}: {plan:any}) {
  if (!plan) return <p>構築条件を確認できません。生成 YAML を確認してください。</p>;
  const nodes = Object.entries<any>(plan.nodes).sort((a,b)=>a[1].delay-b[1].delay);
  if (!nodes.length) return <p>自動起動の対象外です。生成 YAML を確認してください。</p>;
  return <details>
    <summary>構築条件と起動順を確認（計画値）</summary>
    {!plan.kind_review && <p>必要量の目安　{plan.resources.cpu} vCPU ／ {plan.resources.memory_mib} MiB ／ Docker {Math.ceil(plan.resources.docker_bytes/2**30)} GiB</p>}
    <KindReview review={plan.kind_review}/>
    {plan.restricted && !plan.kind_review && <p>kind の補助 Image を含む実行条件を固定できないため、混在構成の自動起動は利用できません。</p>}
    <p>開始時刻は起動指示からの予定です。実際の起動・反映は稼働記録と点検で確認してください。</p>
    <ol>{nodes.map(([name,n])=><li key={name}>{name}（{n.kind}）／ {n.delay} 秒後
      {n.management && " ／ 管理 IP "+n.management}
      {n.delivery==="startup" ? " ／ 起動時に読み込み、再投入せず確認" : n.delivery==="post_boot" ? " ／ 起動後に投入し確認" : ""}
    </li>)}</ol>
  </details>;
}
