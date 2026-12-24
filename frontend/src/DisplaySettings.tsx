import { WaitingAdmin } from "./waiting/Settings";
import React, { useEffect, useState, useRef } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  Checkbox,
  FormGroup,
  TextInput,
  Title,
} from "@patternfly/react-core";

import { defaultBranding, faviconPresets, faviconUpload } from "./Branding";

export function DisplaySettings({
  request,
}: {
  request: (path: string, body?: object, revision?: number) => Promise<any>;
}) {
  const [current, setCurrent] = useState<any>(null),
    [name, setName] = useState("alred");
  const [color, setColor] = useState("auto"),
    [size, setSize] = useState(26);
  const [icon, setIcon] = useState(defaultBranding.favicon_preset),
    [upload, setUpload] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const uploadVersion = useRef(0);
  useEffect(
    () => () => {
      uploadVersion.current++;
    },
    [],
  );
  function hydrate(v: any) {
    setCurrent(v);
    setName(v.header_display_name);
    setColor(v.header_text_color);
    setSize(v.header_font_size);
    setIcon(v.favicon_preset);
    setUpload(null);
  }
  async function selectImage(file?: File) {
    const version = ++uploadVersion.current;
    setConfirmed(false);
    setError("");
    setUpload(null);
    if (!file) return;
    setUploading(true);
    try {
      const encoded = await faviconUpload(file);
      if (version === uploadVersion.current) {
        setUpload(encoded);
        setIcon("custom");
      }
    } catch (e) {
      if (version === uploadVersion.current)
        setError("画像を読み込めません。" + (e as Error).message);
    } finally {
      if (version === uploadVersion.current) setUploading(false);
    }
  }
  const previewIcon =
    icon === "custom"
      ? upload
        ? `data:image/png;base64,${upload}`
        : current?.favicon_preset === "custom"
          ? current.favicon_url
          : undefined
      : `/favicon-presets/${icon}`;
  const [password, setPassword] = useState(""),
    [reason, setReason] = useState("");
  const [confirmed, setConfirmed] = useState(false),
    [busy, setBusy] = useState(false);
  const [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  async function load() {
    setBusy(true);
    setError("");
    setPassword("");
    setConfirmed(false);
    try {
      const v = await request("display-settings");
      hydrate(v);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    void load();
  }, []);
  const valid =
    Array.from(name.trim()).length >= 1 &&
    Array.from(name.trim()).length <= 40 &&
    !/[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u.test(name.trim());
  async function save() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const v = await request(
        "admin/display-settings",
        {
          revision: current.revision,
          header_display_name: name,
          header_text_color: color,
          header_font_size: size,
          favicon_preset: icon,
          ...(upload ? { favicon_png: upload } : {}),
          reason,
          current_password: password,
        },
        current.revision,
      );
      hydrate(v.result);
      setConfirmed(false);
      setReason("");
      setNotice("表示設定を保存しました。");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPassword("");
      setBusy(false);
    }
  }
  return (
    <Card>
      <CardBody>
        <Title headingLevel="h1">表示設定</Title>
        <p>
          全
          Project・全利用者に共通の表示設定です。表示名はブラウザーのタブ名とログイン画面にも使用します。表示名・favicon
          はログイン前にも表示します。Project 名・製品名・CLI 名は変更しません。
        </p>
        {error && <Alert isInline variant="danger" title={error} />}
        {notice && <Alert isInline variant="success" title={notice} />}
        <FormGroup label="ヘッダー表示名" fieldId="header-display-name">
          <TextInput
            id="header-display-name"
            value={name}
            onChange={(_, v) => {
              setName(v);
              setConfirmed(false);
            }}
            isDisabled={busy || !current}
          />
        </FormGroup>
        <p>1～40 文字。改行・制御文字は使用できません。</p>
        <fieldset
          disabled={busy || !current || uploading}
          className="brand-options"
        >
          <legend>文字の表示</legend>
          <label>
            文字色
            <select
              aria-label="文字色"
              value={color === "auto" ? "auto" : "custom"}
              onChange={(e) => {
                setColor(e.target.value === "auto" ? "auto" : "#151515");
                setConfirmed(false);
              }}
            >
              <option value="auto">テーマに合わせる（既定）</option>
              <option value="custom">色を指定</option>
            </select>
          </label>
          {color !== "auto" && (
            <label>
              指定する文字色
              <input
                type="color"
                aria-label="指定する文字色"
                value={color}
                onChange={(e) => {
                  setColor(e.target.value);
                  setConfirmed(false);
                }}
              />
            </label>
          )}
          <label>
            文字サイズ（px）
            <input
              type="number"
              aria-label="文字サイズ（px）"
              min={16}
              max={40}
              value={size}
              onChange={(e) => {
                setSize(Number(e.target.value));
                setConfirmed(false);
              }}
            />
          </label>
          <p>16～40 px。既定は 26 px です。</p>
          {(!Number.isInteger(size) || size < 16 || size > 40) && (
            <p role="alert">文字サイズは 16～40 の整数を指定してください。</p>
          )}
        </fieldset>
        <fieldset
          disabled={busy || !current || uploading}
          className="brand-options"
        >
          <legend>favicon</legend>
          <div className="favicon-presets">
            {faviconPresets.map((p) => (
              <label key={p.id} className={icon === p.id ? "selected" : ""}>
                <input
                  type="radio"
                  name="favicon-preset"
                  checked={icon === p.id}
                  onChange={() => {
                    setIcon(p.id);
                    setUpload(null);
                    setConfirmed(false);
                  }}
                />
                <img
                  src={`/favicon-presets/${p.id}`}
                  alt=""
                  width={40}
                  height={40}
                />
                {p.label}
              </label>
            ))}
            <label>
              <input
                type="radio"
                name="favicon-preset"
                checked={icon === "custom"}
                onChange={() => {
                  setIcon("custom");
                  setConfirmed(false);
                }}
              />
              画像アップロード
            </label>
          </div>
          {icon === "custom" && (
            <label>
              favicon の画像（PNG／JPEG）
              <input
                type="file"
                accept="image/png,image/jpeg"
                aria-label="favicon の画像（PNG／JPEG）"
                onChange={(e) => void selectImage(e.target.files?.[0])}
              />
            </label>
          )}
          <p>
            2 MiB 以下。256×256
            に変換し、縦横比を保って余白を付けます。秘密情報を含む画像は使用しないでください。
          </p>
        </fieldset>
        {uploading && <p role="status">画像を変換しています。</p>}
        <p>プレビュー（明るい背景／暗い背景）</p>
        <div className="brand-previews">
          {["light", "dark"].map((theme) => (
            <div key={theme} className={`brand-preview ${theme}`}>
              {previewIcon && (
                <img
                  src={previewIcon}
                  alt="favicon プレビュー"
                  width={32}
                  height={32}
                />
              )}
              <strong
                title={name.trim()}
                style={{
                  color: color === "auto" ? undefined : color,
                  fontSize: `${Math.min(40, Math.max(16, size || 26))}px`,
                }}
              >
                {name.trim()}
              </strong>
            </div>
          ))}
        </div>
        <p>
          favicon
          はブラウザーのタブに表示します。ヘッダーの文字色を指定した場合は、明暗どちらでも読める色を選んでください。
        </p>
        <Button
          variant="secondary"
          isDisabled={busy || uploading}
          onClick={() => {
            setName("alred");
            setColor(defaultBranding.header_text_color);
            setSize(defaultBranding.header_font_size);
            setIcon(defaultBranding.favicon_preset);
            setUpload(null);
            setConfirmed(false);
          }}
        >
          既定値に戻す
        </Button>{" "}
        <Button
          variant="link"
          isDisabled={busy || uploading}
          onClick={() => void load()}
        >
          保存済み設定を再取得
        </Button>
        <FormGroup label="変更理由" fieldId="display-reason">
          <TextInput
            id="display-reason"
            value={reason}
            onChange={(_, v) => setReason(v)}
            maxLength={500}
          />
        </FormGroup>
        <FormGroup label="自分の現在のパスワード" fieldId="display-password">
          <TextInput
            id="display-password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(_, v) => setPassword(v)}
          />
        </FormGroup>
        <Checkbox
          id="display-confirm"
          label="プレビューを確認し、全利用者の表示設定を変更します"
          isChecked={confirmed}
          onChange={(_, v) => setConfirmed(v)}
        />
        <Button
          isDisabled={
            busy ||
            uploading ||
            !current ||
            !Number.isInteger(size) ||
            size < 16 ||
            size > 40 ||
            (icon === "custom" &&
              !upload &&
              current?.favicon_preset !== "custom") ||
            !valid ||
            !confirmed ||
            !reason.trim() ||
            !password
          }
          onClick={() => void save()}
        >
          再認証して保存
        </Button>
        <WaitingAdmin />
      </CardBody>
    </Card>
  );
}
