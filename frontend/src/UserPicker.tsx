import React, { useEffect, useId, useRef, useState } from "react";
import { FormGroup, TextInput } from "@patternfly/react-core";

type Candidate = { username: string };
type Props = {
  scopeId: string;
  value: string;
  onChange: (value: string) => void;
  get: (path: string) => Promise<any>;
};

export function UserPicker({ scopeId, value, onChange, get }: Props) {
  const id = useId();
  const load = useRef(get);
  load.current = get;
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const [result, setResult] = useState<{
    query: string;
    items: Candidate[];
    more: boolean;
    error: string;
  } | null>(null);
  const query = value.trim().toLowerCase();
  const valid = /^[a-z0-9._-]{1,64}$/.test(query);
  useEffect(() => {
    let live = true;
    setResult(null);
    setActive(-1);
    if (!valid) return;
    const timer = window.setTimeout(() => {
      load
        .current(
          `iam/scopes/${encodeURIComponent(scopeId)}/member-candidates?q=${encodeURIComponent(query)}`,
        )
        .then((data) => {
          if (live)
            setResult({
              query,
              items: data.items,
              more: data.has_more,
              error: "",
            });
        })
        .catch((error) => {
          if (live)
            setResult({ query, items: [], more: false, error: error.message });
        });
    }, 250);
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [query, scopeId, valid]);
  const current = result?.query === query ? result : null;
  const items = current?.items || [];
  const expanded = open && valid;
  const choose = (item: Candidate) => {
    onChange(item.username);
    setOpen(false);
    setActive(-1);
  };
  return (
    <FormGroup label="対象ユーザー名" fieldId={id} isRequired>
      <TextInput
        id={id}
        aria-label="対象ユーザー名"
        role="combobox"
        aria-autocomplete="list"
        aria-expanded={expanded}
        aria-controls={expanded ? `${id}-options` : undefined}
        aria-activedescendant={
          expanded && active >= 0 && items[active]
            ? `${id}-option-${active}`
            : undefined
        }
        aria-describedby={`${id}-help`}
        value={value}
        maxLength={64}
        autoComplete="off"
        isRequired
        placeholder="ユーザー名の一部を入力"
        onChange={(_, text) => {
          onChange(text);
          setActive(-1);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            setOpen(true);
            if (items.length)
              setActive((index) =>
                event.key === "ArrowDown"
                  ? (index + 1) % items.length
                  : index <= 0
                    ? items.length - 1
                    : index - 1,
              );
          } else if (event.key === "Escape") {
            event.preventDefault();
            setOpen(false);
            setActive(-1);
          } else if (
            event.key === "Enter" &&
            expanded &&
            active >= 0 &&
            items[active]
          ) {
            event.preventDefault();
            choose(items[active]);
          }
        }}
      />
      <p id={`${id}-help`}>
        一部を入力して候補から選択できます。完全なユーザー名の直接入力も可能です。
      </p>
      {expanded && (
        <>
          <ul
            id={`${id}-options`}
            role="listbox"
            aria-label="ユーザー候補"
            className="user-candidates"
          >
            {items.map((item, index) => (
              <li
                key={item.username}
                id={`${id}-option-${index}`}
                role="option"
                aria-selected={active === index}
                onMouseDown={(event) => event.preventDefault()}
                onMouseEnter={() => setActive(index)}
                onClick={() => choose(item)}
              >
                {item.username}
              </li>
            ))}
          </ul>
          <p role="status">
            {!current
              ? "候補を検索中…"
              : current.error
                ? current.error
                : current.more
                  ? "先頭 20 件です。さらに入力して絞り込んでください。"
                  : items.length
                    ? `${items.length} 件の候補`
                    : "候補がありません。入力を変更するか、ユーザー名を確認してください。"}
          </p>
        </>
      )}
    </FormGroup>
  );
}
