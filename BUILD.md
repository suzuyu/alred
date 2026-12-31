# alred をソースからビルドする

配布バイナリで試す場合は [インストール手順](./README.md#利用を始める)を参照してください。
このガイドは Linux x86_64 の公開ソースを使い、自分でビルドして検証するためのものです。
各手順はリポジトリのルートから Bash で実行します。

| 目的 | 手順 | 出力 |
|---|---|---|
| 手元の Linux で CLI と WebUI を試す | [ローカルビルド](#ローカルビルド) | `dist/alred` |
| 配布用と同じ glibc 条件で作る | [隔離ビルド](#隔離ビルド) | バイナリ、SHA-256、CycloneDX SBOM |
| Python パッケージで動作を確認する | [wheel の検証](#python-wheel-で-cli-と-webui-を検証する) | 一時環境の wheel |

Python 3.11、uv、Node.js 22、npm を用意してください。生成済み WebUI はソースに含まれません。
初回の依存取得にはネットワーク接続が必要です。HTTPS の試験は一時環境のループバックで完結し、機器へ接続しません。

## ローカルビルド

新しく取得したソースで実行します。既存の `dist/alred` がある場合は先に別の場所へ保管してください。
バイナリが要求する glibc はビルド環境に依存します。

```bash
(
  set -eu
  uv sync --frozen --group dev --group build --python 3.11
  npm ci --prefix frontend --ignore-scripts --no-audit --no-fund
  npm run check --prefix frontend
  npm run build --prefix frontend
  .venv/bin/python -m PyInstaller --clean --noconfirm alred.spec
  ./dist/alred --version
  ./dist/alred --help
  .venv/bin/python scripts/smoke_webui.py --command ./dist/alred
)
```

バージョンとヘルプが表示され、WebUI の画面取得、ログイン、ログアウト、終了の試験が成功することを確認します。
画面資材を変更した場合は、PyInstaller を実行する前に WebUI を再生成してください。

## WebUI の再配布

ソースには [LICENSE](./LICENSE)、[第三者表示](./THIRD_PARTY_LICENSES.txt)、`frontend/licenses/` と各ファイルの表示を残してください。改変したファイルには変更した旨を明示し、適用される著作権・帰属表示を保持してください。

Packet Runner のコードと猫のアニメーションは ChatGPT を利用して制作しました。猫の画像（`frontend/src/waiting/runner/run.png`）は生成した GIF の 8 コマを横に並べたものです。許諾できる権利の範囲で、コード、画像、その埋め込み版に本体と同じ Apache License 2.0 を適用します。React などの第三者コンポーネントには各ライセンスが適用されます。

WebUI のビルドでは使用したパッケージの版とライセンス本文を `static/THIRD_PARTY_LICENSES.txt` にまとめ、ルートの LICENSE と合わせた `static/assets/LICENSE.txt` を生成します。画面を含む wheel や単体バイナリを再構成する場合もこれらを含め、「alred 情報」から閲覧できることを確認してください。単体バイナリにはルートの LICENSE と第三者表示も収録します。ネイティブライブラリの配布条件は下記を参照してください。

API リファレンスは `swagger-ui` のブラウザー向け ES モジュールを esbuild で組み立てます。DOMPurify と js-yaml も lock から解決し、配布版の検証時に 3 部品の版を JavaScript のビルド記録と照合します。依存を更新したときは、固定した依存一覧と最終バイナリの SBOM の両方を診断してください。

## 隔離ビルド

標準は glibc 2.17 向けです。追加で Docker、GNU readelf、curl、sha256sum が必要です。
Docker イメージの作成と依存取得、最後の OSV 照合には外部接続が必要です。
OSV への照合対象は配布物の Python・npm パッケージ名と版です。

```bash
(
  set -eu
  work=$(mktemp -d)
  echo "取り出し先 $work/source/dist"
  uv venv --python 3.11 "$work/tools"
  export PATH="$work/tools/bin:$PATH"
  uv pip install --python "$work/tools/bin/python" -r packaging/linux/requirements-build.lock 'cyclonedx-python-lib[validation]==9.1.0'
  bash scripts/install_security_tool.sh osv-scanner "$work/tools/bin"
  python3 scripts/stage_release.py "$work/source"
  "$work/source/scripts/build_public_candidate.sh" glibc217
  cd "$work/source/dist"
  sha256sum --check alred-linux-x86_64-glibc217.sha256
)
```

[入力一覧](packaging/public/public-source.txt)のファイルを新しいディレクトリにコピーし、
ファイルごとの SHA-256 を `source-manifest.json` に記録します。未コミットの変更も読み取ります。
再試行時は新しい出力先で手順を最初から実行してください。

| ファイル | 確認内容 |
|---|---|
| `alred-linux-x86_64-glibc217` | CPU、要求 glibc、起動、CLI と HTTPS の試験 |
| `alred-linux-x86_64-glibc217.sha256` | 同じディレクトリで上記の照合を実行 |
| `alred-linux-x86_64-glibc217.cdx.json` | バイナリのハッシュ、Python と WebUI の収録部品、ライセンス |

スクリプトは SBOM の生成・照合後に実行試験と OSV 照合を行います。ファイルが生成されても、
終了コードが 0 になるまで成功とは扱いません。照合漏れや通信障害も失敗になります。
異なる glibc 向けのビルドは、新しい出力先で `glibc217` を `glibc228` または `glibc234` に置き換えます。

## SBOM とライセンス

SBOM では上流が宣言したライセンス、ビルドイメージ内の RPM 所有情報、同梱する CPython と拡張モジュールの対応を区別して記録します。共有ライブラリや wheel に静的リンクされた部品、事前に束ねられた JavaScript の内部依存については上流のライセンス文書・部品情報も確認してください。

標準 glibc 2.17 版では、パッケージ・ランタイム・収録ネイティブファイルの版またはライセンスが欠けると、SBOM 検証は対象の識別子を表示して失敗します。CPython 標準拡張の版は収録元の CPython の版です。`acknowledgement: declared` は上流のライセンス宣言を示します。拡張に含まれる第三者コードの条件は、該当するソースの表示も確認してください。[CPython のライセンスと第三者表示](https://docs.python.org/3.11/license.html)

標準の glibc 2.17 版では、CPython、libffi 3.8.3、OpenSSL、Expat、cffi、cryptography の固定ソースを SHA-256 で照合します。
[12 月 22 日](https://openssl-library.org/news/secadv/20261222.txt)と[12 月 29 日](https://openssl-library.org/news/secadv/20261229.txt)の勧告に対応するため、OpenSSL 3.5.10 に上流の修正 6 件を順に適用し、実測版を `3.5.10+alred.20261229` として区別します。各パッチの SHA-256 と適用順は [Dockerfile](packaging/linux/Dockerfile.glibc217)を参照してください。
cryptography は Rust と maturin をビルダー内で取得して上流の Cargo.lock からビルドし、CPython と同じ OpenSSL を動的に読み込みます。ビルドには Rust の配布サイトと crates.io への接続も必要です。
SBOM の `libssl.so.3`、`libcrypto.so.3`、`ossl-modules/legacy.so` と `_rust.abi3.so` の `alred:bundled-openssl-version` が同じ修正済み版であること、`_ctypes` と `_cffi_backend` が同じ `libffi.so.8` を使うことを検証します。
この構成は標準バイナリに適用されます。個別の Python 環境で PyPI から導入した wheel の OpenSSL は別途確認してください。

隔離ビルドの最後に、ホストから OSV に配布物の Python・npm パッケージ名と版を照合します。該当情報、通信障害、照合漏れがあればビルド手順は失敗で終了します。修正・再ビルド後に同じ手順を実施してください。既存候補の再診断は `python3 scripts/audit_release.py <配布バイナリ>` で実施できます。CPython、ネイティブライブラリ、事前バンドル済み JavaScript の内部部品は、ビルド証跡と上流の修正情報を別途照合してください。

標準版に同梱する圧縮ライブラリは bzip2 1.0.8、liblzma 5.8.5、zlib 1.4 です。いずれもソースの SHA-256 を照合し、配布物に入ったライブラリで旧形式の展開と往復圧縮を確認します。GNU Readline は除外します。libgcc と libuuid の対応ソース（CentOS のパッチと spec を含む）、検証用 SHA-256、GPL 本文、GCC の例外条項、libuuid の一部に適用する LGPL 本文、および各ライブラリの表示は[ネイティブライブラリの配布資料](./packaging/linux/NATIVE_LICENSES.txt)に記載しています。配布者は当該 SRPM のコピーを保管し、配布期間中はダウンロード可能な状態を維持してください。

CPython、OpenSSL、PyInstaller の bootloader・実行時 hook、および Python 依存の著作権・許諾文は、配布版と同じタグのソースから参照できます。標準バイナリにも同じ資料を収録しています。[ランタイムの配布資料](./packaging/linux/RUNTIME_NOTICES.txt) ／ [第三者ソフトウェアの案内](./THIRD_PARTY_LICENSES.txt)

## Python wheel で CLI と WebUI を検証する

公開ソースには生成済みの WebUI が含まれていません。`uv build --wheel` だけでは画面が入らないため、先に Node.js 22 と npm で画面を生成します。次の手順は Linux 上で Python 3.11 と uv を使い、リポジトリのルートから実行します。検証用の wheel は GitHub Release の配布対象外です。

```bash
(
  set -eu
  work=$(mktemp -d)
  python3 scripts/stage_release.py "$work/source"
  cd "$work/source"
  npm ci --prefix frontend --ignore-scripts --no-audit --no-fund
  npm run build --prefix frontend
  uv build --wheel --out-dir "$work/dist"
  export UV_PROJECT_ENVIRONMENT="$work/venv"
  uv sync --frozen --no-dev --no-install-project --python 3.11
  uv pip install --python "$work/venv/bin/python" --no-deps "$work"/dist/*.whl
  "$work/venv/bin/alred" --version
  "$work/venv/bin/python" scripts/smoke_webui.py --command "$work/venv/bin/alred"
)
```

一時 Project で画面の読み込み、HTTPS ログイン、ログアウト、正常終了を確認します。試験用のサーバーはループバックで起動し、機器には接続しません。
