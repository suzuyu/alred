import React, { useState } from "react";
import { Alert, Button, Title } from "@patternfly/react-core";
import { CliCode } from "./OfflineAnalysis";

export type SetupPlan = {
  account: "new" | "existing" | "login";
  username: string;
  root: string;
  subnet: string;
  network: "direct" | "proxy" | "offline";
  images: Record<string, string>;
};
export const initialSetup: SetupPlan = {
  account: "existing",
  username: "",
  root: "",
  subnet: "",
  network: "offline",
  images: {},
};
export function initialPlan(server: {
  transport: string;
  runtime_root: string;
  operator_setup?: { username: string };
}): SetupPlan {
  if (server.transport !== "ssh") return initialSetup;
  const standard =
    !!server.operator_setup || server.runtime_root === "/home/clab/alred-clab";
  return {
    ...initialSetup,
    account: standard ? "existing" : "login",
    username: standard ? (server.operator_setup?.username ?? "clab") : "",
    root: server.runtime_root,
  };
}

type FieldsProps = {
  plan: SetupPlan;
  update: (p: SetupPlan) => void;
  server: { transport: string; runtime_root: string };
};
export function AccountFields({ server, plan, update }: FieldsProps) {
  const ssh = server.transport === "ssh";
  const set = (p: Partial<SetupPlan>) => update({ ...plan, ...p });
  const login = plan.account === "login";
  return (
    <fieldset className="clab-setup">
      <legend>運用ユーザーと作業ディレクトリ</legend>
      {ssh && (
        <p>
          運用ユーザーは既定で clab
          です。診断でユーザーの有無を確認します。自動設定はサーバーの「設定変更」で許可した項目だけ選べます。
        </p>
      )}
      <div className="composition-fields">
        <label>
          Containerlab の運用ユーザー
          <select
            id="clab-account"
            value={plan.account}
            onChange={(e) => {
              const account = e.target.value as SetupPlan["account"];
              set({
                account,
                username:
                  account === "login"
                    ? ""
                    : plan.username || (account === "new" || ssh ? "clab" : ""),
                root: "",
              });
            }}
          >
            <option value="existing">
              {ssh ? "名前を指定して確認（専用・既存）" : "既存ユーザーを使用"}
            </option>
            {ssh && (
              <option value="login">SSH ログインユーザーをそのまま使用</option>
            )}
            <option value="new">運用ユーザーの新規作成を計画</option>
          </select>
        </label>
        {!login && (
          <label>
            運用ユーザー名
            <input
              maxLength={32}
              value={plan.username}
              placeholder={
                ssh || plan.account === "new" ? "clab" : "空欄で接続ユーザー"
              }
              onChange={(e) =>
                set({
                  username: e.target.value,
                  root:
                    plan.root === "/home/" + plan.username + "/alred-clab"
                      ? ""
                      : plan.root,
                })
              }
            />
          </label>
        )}
        <label>
          ラボの作業ディレクトリ
          <input
            value={plan.root}
            placeholder={
              plan.account === "new" && plan.username
                ? "/home/" + plan.username + "/alred-clab"
                : "診断でホームを確認"
            }
            onChange={(e) => set({ root: e.target.value })}
          />
        </label>
        <Button
          variant="link"
          onClick={() => set({ root: server.runtime_root })}
        >
          登録先のパスを使う
        </Button>
      </div>
      {ssh && !login && !plan.username.trim() && (
        <p role="alert">運用ユーザー名を入力してください。</p>
      )}
      <p>
        登録先は <code>{server.runtime_root}</code>{" "}
        です。作業ディレクトリを空欄にすると運用ユーザーのホーム配下の
        alred-clab を提案します。診断だけでは登録先は変わりません。
      </p>
    </fieldset>
  );
}

export function SetupFields({
  plan,
  update,
}: Pick<FieldsProps, "plan" | "update">) {
  const [reference, setRef] = useState("");
  const [source, setSource] = useState("alred");
  const set = (p: Partial<SetupPlan>) => update({ ...plan, ...p });
  return (
    <fieldset className="clab-setup">
      <legend>ネットワークと Image</legend>
      <div className="composition-fields">
        <label>
          管理 IPv4 subnet（任意）
          <input
            placeholder="192.0.2.0/24"
            value={plan.subnet}
            onChange={(e) => set({ subnet: e.target.value })}
          />
        </label>
        <label>
          OS パッケージの取得経路
          <select
            value={plan.network}
            onChange={(e) =>
              set({ network: e.target.value as SetupPlan["network"] })
            }
          >
            <option value="direct">インターネット直接接続</option>
            <option value="proxy">Proxy 経由</option>
            <option value="offline">閉域・持込または内部 repo</option>
          </select>
        </label>
      </div>
      <h4>Image ごとの配布元</h4>
      <p>
        Proxy で外部 Registry が許可されない場合も Alred の登録済み archive
        を使用できます。配布と導入は「Container image 管理」で別に実行します。
      </p>
      <div className="composition-fields">
        <label>
          Image 名と TAG
          <input
            value={reference}
            placeholder="ghcr.io/hellt/network-multitool:latest"
            onChange={(e) => setRef(e.target.value)}
          />
        </label>
        <label>
          Image 配布元
          <select value={source} onChange={(e) => setSource(e.target.value)}>
            <option value="alred">Alred から配布</option>
            <option value="local">配置済みのみ</option>
            <option value="registry">
              {plan.network === "offline" ? "内部" : "許可済み"}{" "}
              Registry（手動）
            </option>
          </select>
        </label>
        <Button
          variant="secondary"
          isDisabled={!reference.trim()}
          onClick={() => {
            set({ images: { ...plan.images, [reference.trim()]: source } });
            setRef("");
          }}
        >
          配布元を追加・更新
        </Button>
      </div>
      {Object.entries(plan.images).map(([ref, method]) => (
        <div key={ref} style={{ overflowWrap: "anywhere" }}>
          {ref}　
          {method === "alred"
            ? "Alred から配布"
            : method === "local"
              ? "配置済みのみ"
              : "Registry（手動）"}
          <Button
            variant="link"
            onClick={() => {
              const images = { ...plan.images };
              delete images[ref];
              set({ images });
            }}
          >
            除外
          </Button>
        </div>
      ))}
    </fieldset>
  );
}

const mark = (flag: boolean | null) =>
  flag == null ? "未確認" : flag ? "あり" : "なし";
function download(d: any) {
  const blob = new Blob(
    [
      [
        d.server_id,
        d.observed_at,
        d.system.os.PRETTY_NAME || "OS 未確認",
        d.system.architecture,
      ].join(" ／ ") +
        "\n\n" +
        d.steps
          .map((s: any) =>
            [
              s.item,
              s.current + " → " + s.target,
              s.authority + " ／ " + s.impact,
              s.action,
              s.verify,
            ].join("\n"),
          )
          .join("\n\n"),
    ],
    { type: "text/plain;charset=utf-8" },
  );
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = d.server_id + "-setup.txt";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}
function WorkspaceChoice({
  data,
  server,
  adopt,
  configure,
}: {
  data: any;
  server: any;
  adopt: (path: string, allow: boolean) => void;
  configure: () => void;
}) {
  const { account, directory, conflicts } = data;
  const path = directory.path;
  const same = server.runtime_root === path;
  const granted = same && !!server.allow_create_root;
  const [allow, setAllow] = useState(false);
  const verified =
    server.transport !== "ssh" || account.status === "本人確認済み";
  const eligible = verified && data.creation_eligible === true;
  return (
    <section
      id="clab-workspace"
      tabIndex={-1}
      className="clab-workspace"
      aria-label="ラボの作業ディレクトリ"
    >
      <Title headingLevel="h3">実行環境の設定</Title>
      <p>
        Containerlab の運用ユーザー　<strong>{account.name}</strong>（
        {account.status}）
      </p>
      <p>
        ラボの作業ディレクトリには、生成した構成ファイルや機器の設定を転送します。
      </p>
      <p>
        登録先　<code>{server.runtime_root}</code>
      </p>
      <p>
        {data.plan.root
          ? "指定した候補"
          : account.status === "新規作成予定"
            ? "作成予定のホームからの候補"
            : "ホームからの候補"}
        　<strong>{path || "未確認"}</strong>（{directory.status}）
      </p>
      {conflicts.length > 0 && (
        <Alert
          isInline
          variant="warning"
          title={"作業場所が重複しています　" + conflicts.join("、")}
        />
      )}
      <Button variant="secondary" onClick={configure}>
        運用ユーザー・作業ディレクトリを変更
      </Button>
      {verified && granted && (
        <p>
          作成許可は登録済みです。取り消す場合は「設定変更」の「詳細設定」を開いてください。
        </p>
      )}
      {eligible && !granted && (
        <>
          <label>
            <input
              type="checkbox"
              checked={allow}
              onChange={(e) => setAllow(e.target.checked)}
            />{" "}
            このディレクトリの作成を許可する
          </label>
          <p>
            許可を保存した後に再診断し、今回の作成を確認するまで実行されません。
          </p>
        </>
      )}
      {verified && !eligible && directory.status !== "適合" && (
        <p>
          作成を許可するには、運用ユーザー本人で接続し、本人所有の親ディレクトリを確認して再診断してください。
        </p>
      )}
      {verified && path && !conflicts.length && (!same || allow) && (
        <>
          {!same && server.allow_create_root && (
            <p>登録先を変えると以前の作成許可は引き継がれません。</p>
          )}
          <Button onClick={() => adopt(path, eligible && allow)}>
            登録内容を確認
          </Button>
        </>
      )}
    </section>
  );
}

export function SetupReport({
  next,
  result,
  server,
  adopt,
  configure,
  apply,
  disabled,
}: {
  next: React.ReactNode;
  result: any;
  server: any;
  adopt: (path: string, allow: boolean) => void;
  configure: () => void;
  apply: () => void;
  disabled: boolean;
}) {
  const [confirmed, setConfirmed] = useState(false);
  const d = result.data,
    s = d.system,
    dir = d.directory;
  return (
    <section
      id="clab-report"
      tabIndex={-1}
      aria-label="初回診断結果"
      style={{ overflowWrap: "anywhere" }}
    >
      {!d.provisioning && (
        <>
          <Title headingLevel="h3">
            接続確認済み　
            {server.transport === "ssh" && "SSH ログインユーザー　"}
            {d.login.user}（UID {d.login.uid}）
          </Title>
          <p>
            {d.observed_at} ／ {d.server_id} ／ revision {d.revision}
          </p>
        </>
      )}
      {!s ? (
        <p>続いて認証情報を再入力し、「サーバーを診断」を押してください。</p>
      ) : (
        <>
          {next}
          {!d.provisioning && (
            <WorkspaceChoice
              data={d}
              server={server}
              adopt={adopt}
              configure={configure}
            />
          )}
          <details className="clab-advanced">
            <summary>資源と実行環境の詳細</summary>
            <dl
              style={{
                display: "grid",
                gridTemplateColumns: "minmax(6rem, 22%) 1fr",
                gap: "0.55rem",
              }}
            >
              {Object.entries({
                OS: [s.os.PRETTY_NAME || "未確認", s.architecture].join(" ／ "),
                "CPU・メモリ":
                  (s.cpu ?? "未確認") +
                  " vCPU ／ 合計 " +
                  (s.memory_mib ?? "未確認") +
                  " MiB ／ 利用可能 " +
                  (s.available_mib ?? "未確認") +
                  " MiB",
                仮想化支援:
                  "VMX・SVM " +
                  mark(s.virtualization) +
                  " ／ KVM " +
                  mark(s.kvm.device) +
                  " ／ 読取 " +
                  mark(s.kvm.read) +
                  " ／ 書込 " +
                  mark(s.kvm.write),
                管理網:
                  s.routes +
                  " ／ SELinux " +
                  s.selinux +
                  " ／ firewalld " +
                  s.firewalld,
                運用ユーザー:
                  d.account.name +
                  " ／ " +
                  d.account.status +
                  " ／ " +
                  (d.account.home || "ホーム未確認"),
                作業場所: (dir.path || "未確認") + " ／ " + dir.status,
                ["ディスク（" + d.capacity_path + "）"]: d.capacity
                  ? Math.floor(d.capacity.free_bytes / 2 ** 30) +
                    " GiB 空き ／ 空き inode " +
                    (d.capacity.free_inodes ?? "未確認")
                  : "未確認",
                "Docker データ領域": d.docker_path
                  ? d.docker_path +
                    " ／ " +
                    (d.docker_capacity
                      ? Math.floor(d.docker_capacity.free_bytes / 2 ** 30) +
                        " GiB 空き"
                      : "容量未確認")
                  : "未確認",
                Docker:
                  d.docker.status +
                  " " +
                  (d.docker.version || "") +
                  " ／ daemon " +
                  d.daemon,
                "Docker socket":
                  "存在 " +
                  mark(d.socket.present) +
                  " ／ 書込 " +
                  mark(d.socket.writable),
                Containerlab:
                  d.containerlab.status + " " + (d.containerlab.version || ""),
                Image: d.inventory_complete ? "一覧取得済み" : "一覧未確認",
              }).map(([k, v]) => (
                <React.Fragment key={k}>
                  <dt>
                    <strong>{k}</strong>
                  </dt>
                  <dd>{v}</dd>
                </React.Fragment>
              ))}
            </dl>
          </details>
          {d.images.map((row: any) => (
            <p key={row.reference}>
              {row.reference} ／ {row.source} ／ {row.status}{" "}
              {row.archives.length > 0 &&
                " ／ archive ID " + row.archives.join("、")}
              {row.image_ids.length > 0 &&
                " ／ Image ID " + row.image_ids.join("、")}
            </p>
          ))}
          <details className="clab-advanced" id="clab-manual">
            <summary tabIndex={0}>手動設定と再確認の手順</summary>
            <p>
              設定後は運用ユーザーで「サーバーを診断」を押し、起動前確認はラボごとに行ってください。
            </p>
            <ol>
              {d.steps.map((r: any, i: number) => (
                <li key={i} id={"clab-step-" + r.item} tabIndex={-1}>
                  <strong>{r.item}</strong>　{r.current} → {r.target}
                  <p>
                    {r.authority} ／ {r.impact}
                  </p>
                  <p>
                    {r.action} {r.verify}
                  </p>
                </li>
              ))}
            </ol>
            <Button variant="link" onClick={() => download(d)}>
              手動設定手順をダウンロード
            </Button>
          </details>
          {d.created && (
            <Alert
              variant="success"
              isInline
              title="作業ディレクトリを作成し、所有者と権限を確認しました。"
            />
          )}
          {d.confirmation ? (
            <fieldset id="clab-create-workspace" tabIndex={-1}>
              <legend>今回だけ作成を許可</legend>
              <label>
                <input
                  type="checkbox"
                  checked={confirmed}
                  onChange={(e) => setConfirmed(e.target.checked)}
                />{" "}
                {d.login.user} として {dir.path} を 0700 で新規作成する
              </label>
              <p>
                上の認証情報と理由を再入力してください。既存のファイルやユーザー権限は変更しません。
              </p>
              <Button onClick={apply} isDisabled={disabled || !confirmed}>
                確認したディレクトリを作成
              </Button>
            </fieldset>
          ) : (
            !d.created &&
            !d.provisioning && (
              <p>
                自動作成は登録で許可されたパスに、既存ユーザー本人で再診断した場合に限ります。運用ユーザーの設定は別操作です。
              </p>
            )
          )}
        </>
      )}
      {result.cli ? (
        <details className="clab-advanced">
          <summary>同等の CLI</summary>
          <CliCode label="初回診断の同等 CLI" code={result.cli} />
        </details>
      ) : (
        <p>この経路は Web 専用です。</p>
      )}
    </section>
  );
}
