# SSH 踏み台経由の収集・直接投入・保存

`collect`、`health-check before／after／rollback --collect`、`push-config`、`push-config-dir`、
`write-memory` に対応しています。Web の登録と「収集・正常性確認」の経路選択にも対応しています。
Web の直接投入・保存も対応しています。承認済み managed Overlay の経路継承も対応しています。CLI の資格検証で使う接続オプションは `alred overlay-change qualify --help` で確認できます。

管理者が `ssh-bastion-profiles.yaml` を作成し、
別経路で確認した踏み台の公開鍵を `host_key_ref` の
known_hosts に配置します。秘密鍵方式の場合は定義内の相対 path に鍵を配置し、POSIX では
所有者のみ読み書き可能にします。初回接続で未知の鍵を自動信用する機能はありません。

```bash
alred collect --hosts hosts.yaml --transport ssh \
  --ssh-bastion-profiles ssh-bastion-profiles.yaml \
  --ssh-bastion-route via-lab \
  --bastion-auth runtime-password --ask-bastion-user --ask-bastion-pass \
  --username DEVICE_USER --ask-pass
```

`via-lab` は定義の route ID、`DEVICE_USER` は機器ログインユーザー名へ置き換えます。
踏み台用と機器用の入力は独立しています。実行元で alred を実行し、踏み台へ alred は配置しません。
`auto` でも踏み台指定時は SSH に固定します。失敗時に直接接続へ迂回しません。

保存済み鍵では `--bastion-auth stored-key` を使い、password 用 option を外します。
鍵が暗号化されている場合だけ `--ask-bastion-key-passphrase` を付けます。

Project 内では最寄りの初期化済み Project ID で経路の許可条件を確認します。
単独 CLI では `allowed_projects: ['*']` の明示許可が必要です。
接続先機器の IP／port も route の許可 CIDR／port 内である必要があります。
最終機器のホスト鍵検証は既存の SSH 設定で行い、踏み台の公開鍵だけで機器を信用しないでください。

## 正常性確認と経路の継承

```bash
alred health-check before --collect --hosts hosts.yaml --change-id LAB-CHECK \
  --ssh-bastion-profiles ssh-bastion-profiles.yaml --ssh-bastion-route via-lab \
  --bastion-auth runtime-password --ask-bastion-user --ask-bastion-pass \
  --username DEVICE_USER --ask-pass

alred health-check after --change-id LAB-CHECK \
  --bastion-auth runtime-password --ask-bastion-user --ask-bastion-pass
```

同じ実行ディレクトリ・operations root を使います。after は before の定義と route を継承します。
踏み台認証は毎回入力します。定義・公開鍵・Project が変更された場合は接続前に拒否します。
既存 before の経路を無断で変更して継続することはできません。

## 直接投入と保存

```bash
alred push-config-dir --hosts hosts.yaml --input-dir configs --file-suffix .cfg \
  --ssh-bastion-profiles ssh-bastion-profiles.yaml --ssh-bastion-route via-lab \
  --bastion-auth runtime-password --ask-bastion-user --ask-bastion-pass \
  --username DEVICE_USER --ask-pass
```

対象と Config を確認してから実行します。保存は従来通り明示指定で、投入後保存は `--write-memory`、
単独保存は `write-memory` を使います。接続チェック・投入・保存とも同じ経路です。
route の全対象許可を送信前に確認し、失敗時に直接接続へ切り替えません。
CLI の処理結果・個別失敗・部分成功の契約は従来通りです。

### 他の収集コマンド

同じ踏み台 option を `collect-list`、`collect-run-config`、`collect-run-diff`、
`collect-run-diff-cmd`、`collect-clab`、`check-logging` の live 収集でも指定できます。
`collect-all`、`collect-before-work`、`collect-after-work` は一連の処理で一度だけ踏み台認証を行います。
途中で踏み台が切断された場合に、直接接続へ切り替えたり秘密値を保存して再認証したりしません。
保存済みログだけを確認する `check-logging --no-collect-raw-check` には踏み台 option を指定しません。

## Web で定義を編集する

admin で「alred 設定 → SSH 接続先・踏み台」を開きます。
接続先 ID・hostname／IP・port・known_hosts の参照・許可 Project・認証方式を指定し、
経路ではその接続先と許可する機器宛先 CIDR・port を指定します。新規は無効状態です。
確認した内容で有効化し、差分・変更理由・管理者パスワードを確認して保存します。
YAML の直接編集・アップロード・ダウンロードと保存履歴の読込みも利用できます。
保存するのは参照情報だけです。秘密鍵と検証済み known_hosts は、表示される保存先を
基準に管理者が配置してください。登録だけでは接続や Web の機器操作への適用は行いません。

CLI は保存した `ssh-bastion-profiles.yaml` を `--ssh-bastion-profiles` で指定します。
`check-clab-startup-config` も同じ経路 option で readback できます。実行時認証は
機器用と踏み台用で別に入力します。Web 収集は次の手順で経路を選択します。

### 踏み台のホスト鍵を初回登録する

接続先を保存後、同じ画面の「踏み台のホスト鍵確認」で保存済み接続先を選び、取得します。
IP アドレス指定の初回登録に対応します。表示された fingerprint をサーバー管理者など別の
経路で照合し、完全一致で入力して理由・本人確認パスワードとともに登録してください。
一致する登録鍵は追加不要です。不一致の鍵は自動更新せず、交換・再作成・接続先誤りを
確認してください。DNS 名は管理者が検証済み known_hosts を配置します。


### Web で機器を収集する

「収集・正常性確認 → 機器から収集」の「機器への接続」で SSH 踏み台経路を選択します。
許可された Project・実行元の有効な経路だけが候補になります。経路未選択は直接接続です。
踏み台用と機器用のユーザー名・パスワードをそれぞれ入力します。認証値は今回の実行限りで、
ジョブの保存本文・監査詳細・同等 CLI には残しません。秘密鍵方式は登録済み鍵の参照を使います。

踏み台の既知鍵を先に登録した後、同じ収集画面の「対象全台の SSH 鍵を確認」で、
踏み台経由の機器公開鍵を確認・登録してください。機器の鍵は経路ごとに分離して管理するため、
別の Lab が同じ private IP を使う場合も、別経路の鍵を流用しません。
入力確認後に定義・公開鍵・対象が変わると実行を拒否します。after は before と同じ経路を選び、
秘密値を再入力します。接続失敗時の直接接続への切替はありません。

単一 Fabric の「同等の CLI」は秘密値や Web の入力確認前に表示できます。
踏み台付き複数 Fabric 収集の簡易 CLI は未対応で、入力確認後の固定入力コマンドを使用します。


### Web の直接投入・保存

「直接 Config 投入」「設定保存」の機器接続欄でも同じ踏み台を選択できます。
機器公開鍵は先に「収集・正常性確認」で同じ経路を選んで登録してください。
経路・認証方式・ユーザー名・ホスト鍵は確認時に固定し、変更予約と入力確認を通して実行します。
踏み台の秘密値は実行後に入力欄から消去され、保存済みの確認本文には残りません。
managed Overlay は踏み台で取得した before と同じ経路を使用し、直接接続へ切り替えません。


### managed Overlay の継続

CLI で収集した before からの `overlay-change apply／rollback／save／save-rollback` は、
同じ経路を継承します。実行時に踏み台用の `--bastion-username` と `--ask-bastion-pass`、
または登録済み鍵用の `--bastion-auth stored-key` を指定します。機器の認証入力は別です。
承認時には before の経路も固定し、変更された場合は再確認・再承認が必要です。

Web で収集した before は Web の「承認・投入・rollback」で継続します。
固定経路が表示されるため、その踏み台の認証を入力してください。正常性確認・保存・復旧は
各段階で明示的に実行します。CLI と Web をまたぐ同一 Operation の継続は現段階では未対応です。
この場合「同等の CLI」には制約を表示し、実行元不一致で失敗するコマンドを表示しません。

踏み台付き Web before を使う after についても、CLI への引継ぎは未対応です。
入力確認後の「Web 実行の固定入力を再現」と結果の「同等の CLI」には、この制約を表示します。
CLI で独立した before を収集した場合は、その change ID を指定して CLI の after を実行できます。
機器パスワードや踏み台パスワードを表示コマンドへ埋め込むことはありません。
