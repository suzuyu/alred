import React, { useState } from "react";
import {
  Dropdown,
  DropdownGroup,
  DropdownItem,
  DropdownList,
  MenuToggle,
} from "@patternfly/react-core";

export function AccountMenu({
  username,
  systemAdmin,
  busy,
  onPassword,
  onLogout,
}: {
  username: string;
  systemAdmin: boolean;
  busy: boolean;
  onPassword: () => void;
  onLogout: () => void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <Dropdown
      className="account-menu"
      isOpen={open}
      onOpenChange={setOpen}
      onSelect={(_, value) => {
        setOpen(false);
        if (value === "password") onPassword();
        if (value === "logout") onLogout();
      }}
      popperProps={{ position: "right" }}
      toggle={(ref) => (
        <MenuToggle
          ref={ref}
          className="account-menu-toggle"
          aria-label={`${username} のアカウントメニュー`}
          aria-haspopup="menu"
          isExpanded={open}
          onClick={() => setOpen(!open)}
          variant="plainText"
          title={username}
        >
          {username}
        </MenuToggle>
      )}
    >
      <DropdownGroup
        label={`${username}${systemAdmin ? " · システム管理者" : ""}`}
      >
        <DropdownList>
          <DropdownItem value="password" isDisabled={busy}>
            パスワード変更
          </DropdownItem>
          <DropdownItem value="logout" isDisabled={busy}>
            ログアウト
          </DropdownItem>
        </DropdownList>
      </DropdownGroup>
    </Dropdown>
  );
}
