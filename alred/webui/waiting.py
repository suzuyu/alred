"""Optional waiting displays. No job, device, AI or project data enters this API."""

import hashlib
import json
import os
import secrets
import stat
import unicodedata
from contextlib import contextmanager
from typing import Literal

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .config import WebUIError, atomic_private, private_directory, read_private

Target = Literal["collection", "ai"]
Mode = Literal["off", "character", "packet-runner"]
Skin = Literal[0, 1, 2, 3]
Duration = Literal[60, 180]
Rules = Literal["v18-60-1", "v18"]
RULES: dict[Duration, Rules] = {60: "v18-60-1", 180: "v18"}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Policy(Strict):
    revision: int = Field(default=1, ge=1)
    animations: list[Literal["character"]] = Field(default_factory=list, max_length=1)
    games: list[Literal["packet-runner"]] = Field(default_factory=list, max_length=1)
    skins: list[Skin] = Field(default_factory=lambda: [0, 1, 2, 3], max_length=4)
    animate_on: list[Target] = Field(
        default_factory=lambda: ["collection", "ai"], max_length=2
    )
    play_on: list[Target] = Field(
        default_factory=lambda: ["collection", "ai"], max_length=2
    )
    initial: Mode = "off"
    shared: bool = False
    limit: Literal[5, 10] = 10

    @model_validator(mode="after")
    def valid(self):
        if any(
            len(values) != len(set(values))
            for values in (self.skins, self.animate_on, self.play_on)
        ):
            raise ValueError("Duplicate selection")
        if self.animations and (
            not self.animate_on
            or not self.skins
            or (self.games and not set(self.skins) - {2})
        ):
            raise ValueError("Select an available character and target")
        if self.games and not (
            self.animations and set(self.animate_on).intersection(self.play_on)
        ):
            raise ValueError("Select a supported target")
        if (
            self.shared
            and not self.games
            or self.initial not in ["off", *self.animations, *self.games]
        ):
            raise ValueError("Unsupported default or sharing policy")
        return self


class Choice(Strict):
    revision: int = Field(ge=1)
    mode: Mode
    skin: Skin
    targets: list[Target] = Field(
        default_factory=lambda: ["collection", "ai"], max_length=2
    )


class Display(Strict):
    policy: Policy
    choice: Choice
    key: str


class Administration(Strict):
    current_password: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=500)
    revision: int = Field(ge=1)


class Change(Administration):
    policy: Policy


class Removal(Administration):
    entry: str = Field(pattern=r"^(all|[a-f0-9]{32})$")
    duration: Duration = 180  # Older clients only know the three-minute board.


def identity(db, user):
    # Keep local records separate even on a browser pointing at a replaced database.
    instance = db.execute(
        "SELECT value FROM metadata WHERE key='database_id'"
    ).fetchone()[0]
    return hashlib.sha256(f"waiting:{instance}:{user}".encode()).hexdigest()[:32]


def policy(db):
    row = db.execute("SELECT value FROM metadata WHERE key='waiting-policy'").fetchone()
    return Policy.model_validate_json(row[0]) if row else Policy()


def authorize(store, db, token):
    actor, error = store._session(db, token, readonly=True)
    if error:
        raise error
    return actor


def require_revision(current, expected):
    if current != expected:
        raise WebUIError(
            "WEBUI_CONFLICT", "設定または順位が変わりました。再取得してください。", 409
        )


def change_policy(store, token, body, ip):
    def update(db, actor):
        before = policy(db)
        require_revision(before.revision, body.revision)
        require_revision(before.revision, body.policy.revision)
        after = body.policy.model_copy(update={"revision": before.revision + 1})
        db.execute(
            "INSERT OR REPLACE INTO metadata VALUES ('waiting-policy', ?)",
            (after.model_dump_json(),),
        )
        return after.model_dump(), {
            "before": before.model_dump(),
            "after": after.model_dump(),
        }

    return store._admin_mutation(
        token, body.current_password, body.reason, ip, "waiting.policy.update", update
    )


def preferences(store, token, body=None):
    with store.read_snapshot() if body is None else store.transaction() as db:
        user = authorize(store, db, token)["user_id"]
        rules = policy(db)
        key = "waiting:" + user
        row = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        fallback = next(
            (n for n in rules.skins if n != 2), 2 if 2 in rules.skins else 0
        )
        value = (
            Choice.model_validate_json(row[0])
            if row
            else Choice(revision=1, mode=rules.initial, skin=fallback)
        )
        if body is not None:
            from .audit_usage import require_capacity

            require_revision(value.revision, body.revision)
            if (
                not rules.animations
                or body.mode not in ["off", *rules.animations, *rules.games]
                or body.skin not in rules.skins
            ):
                raise WebUIError(
                    "WEBUI_FORBIDDEN", "この表示は許可されていません。", 403
                )
            require_capacity(store)
            value = body.model_copy(update={"revision": value.revision + 1})
            db.execute(
                "INSERT OR REPLACE INTO metadata VALUES (?,?)",
                (key, value.model_dump_json()),
            )
            store.audit(db, user, "waiting.preferences.update", "success")
        if value.skin not in rules.skins:
            value.skin = fallback
        if not rules.animations:
            value.mode = "off"
        elif value.mode == "packet-runner" and not rules.games:
            value.mode = "character"
        return Display(policy=rules, choice=value, key=identity(db, user))


class Points(Strict):
    packets: int
    near: int
    servers: int
    gear: int
    cores: int
    clear: int
    lives: int
    time: int


class Score(Strict):
    player: str = Field(min_length=1, max_length=12)
    score: int = Field(ge=0, le=100000)
    seconds: int = Field(ge=0, le=180)
    won: bool
    course: Literal[1, 2, 3]
    skin: Skin

    @model_validator(mode="after")
    def nickname(self):
        if self.player != self.player.strip() or any(
            unicodedata.category(c)[0] == "C" or c in "\u2028\u2029"
            for c in self.player
        ):
            raise ValueError("Invalid nickname")
        return self

    def order(self):
        return -self.score, not self.won, self.seconds


class Submission(Score):
    rules: Rules
    duration: Duration
    difficulty: Literal[1]
    ramp: Literal[90]
    practice: Literal[0]
    variant: Literal[0]
    points: Points

    @model_validator(mode="after")
    def breakdown(self):
        if self.rules != RULES[self.duration] or self.seconds > self.duration:
            raise ValueError("Invalid course rules or elapsed time")
        if self.duration == 60 and self.points.lives != (250 if self.won else 0):
            raise ValueError("Invalid one-life bonus")
        values = self.points.model_dump().values()
        if (
            min(values) < 0
            or sum(values) != self.score
            or self.points.clear != (2000 if self.won else 0)
        ):
            raise ValueError("Invalid points")
        return self


class Ranked(Score):
    entry: str = Field(pattern="^[0-9a-f]{32}$")
    recorded_at: int = Field(ge=0)


class Stored(Ranked):
    owner: str = Field(pattern="^[0-9a-f]{32}$")


class Board(Strict):
    schema_version: Literal[1] = 1
    rules: Rules = "v18"
    revision: int = Field(default=1, ge=1)
    entries: list[Stored] = Field(default_factory=list, max_length=10)


class PublicEntry(Ranked):
    mine: bool


class Standings(Strict):
    revision: int
    entries: list[PublicEntry]
    mine: PublicEntry | None


def visible(data, owner, limit):
    rows = [
        PublicEntry(**r.model_dump(exclude={"owner"}), mine=r.owner == owner)
        for r in data.entries
    ]
    return Standings(
        revision=data.revision,
        entries=rows[:limit],
        mine=next((r for r in rows if r.mine), None),
    )


def unavailable():
    return WebUIError(
        "WEBUI_WAITING_STORAGE",
        "共有記録を確認できません。管理者に保存先の確認を依頼してください。",
        503,
    )


@contextmanager
def locked_board(store, duration: Duration = 180):
    # Lock the stable sibling, never the file that is atomically replaced.
    import fcntl

    folder = store.state / "packet-runner"
    path = folder / ("leaderboard-60-1.json" if duration == 60 else "leaderboard.json")
    try:
        private_directory(folder)
        fd = os.open(
            path.with_suffix(".lock"),
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
        )
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
            ):
                raise unavailable()
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                board = Board.model_validate_json(
                    read_private(path, 32768, single_link=True)
                )
                if (
                    board.model_fields_set != set(Board.model_fields)
                    or board.rules != RULES[duration]
                    or any(r.seconds > duration for r in board.entries)
                    or len({r.owner for r in board.entries}) != len(board.entries)
                    or len({r.entry for r in board.entries}) != len(board.entries)
                    or board.entries != sorted(board.entries, key=Score.order)
                ):
                    raise unavailable()
            except FileNotFoundError:
                board = Board(rules=RULES[duration])
            yield path, board
        finally:
            os.close(fd)
    except BlockingIOError as exc:
        raise WebUIError(
            "WEBUI_WAITING_BUSY", "共有記録を更新中です。再取得してください。", 409
        ) from exc
    except (OSError, ValidationError) as exc:
        raise unavailable() from exc


def permitted(db, actor):
    rules = policy(db)
    if not rules.shared or "packet-runner" not in rules.games:
        raise WebUIError("WEBUI_FORBIDDEN", "この操作は利用できません。", 403)
    return identity(db, actor["user_id"]), rules


def save_board(path, data, entries):
    data.entries = entries
    data.revision += 1
    atomic_private(path, data.model_dump_json().encode())


def ranking(store, token, submission=None, remove=None, *, duration: Duration = 180):
    if submission is not None:
        duration = submission.duration
    with store.read_snapshot() as db:
        permitted(db, authorize(store, db, token))
    with locked_board(store, duration) as (path, data), store.read_snapshot() as db:
        owner, rules = permitted(db, authorize(store, db, token))
        existing = next((r for r in data.entries if r.owner == owner), None)
        others = [r for r in data.entries if r.owner != owner]
        if remove is not None:
            if existing is None or existing.entry != remove:
                raise WebUIError(
                    "WEBUI_CONFLICT",
                    "削除対象が変わりました。再取得してください。",
                    409,
                )
            save_board(path, data, others)
        if submission and (not existing or submission.order() < existing.order()):
            if submission.skin not in rules.skins:
                raise WebUIError(
                    "WEBUI_FORBIDDEN", "キャラクターを選び直してください。", 403
                )
            if existing and store.clock() < existing.recorded_at + 3:
                raise WebUIError(
                    "WEBUI_WAITING_BUSY", "少し待って登録してください。", 429
                )
            updated = Stored(
                **submission.model_dump(include=set(Score.model_fields)),
                owner=owner,
                entry=secrets.token_hex(16),
                recorded_at=int(store.clock()),
            )
            rows = sorted([*others, updated], key=Score.order)[:10]
            if updated in rows:
                save_board(path, data, rows)
        return visible(data, owner, rules.limit)


def moderate(store, token, body, ip):
    with store.read_snapshot() as db:
        actor = authorize(store, db, token)
        if not actor["system_admin"]:
            raise WebUIError(
                "WEBUI_ADMIN_REQUIRED", "システム管理者だけが操作できます。", 403
            )
        permitted(db, actor)
    with locked_board(store, body.duration) as (path, data):
        rows = [r for r in data.entries if body.entry not in ("all", r.entry)]

        def approve(db, actor):
            permitted(db, actor)
            require_revision(data.revision, body.revision)
            if len(rows) == len(data.entries):
                raise WebUIError("WEBUI_CONFLICT", "削除対象がありません。", 409)
            return {"saved": False}, {
                "entry": body.entry,
                "revision": data.revision,
                "duration": body.duration,
            }

        # Commit authentication and audited authorization before touching the file.
        new_token, result = store._admin_mutation(
            token,
            body.current_password,
            body.reason,
            ip,
            "waiting.removal.authorize",
            approve,
        )
        try:
            save_board(path, data, rows)
            result["saved"] = True
        except OSError:
            # Return the rotated session even if the filesystem failed.
            result["error"] = "WEBUI_WAITING_STORAGE"
        return new_token, result


def register(app, store, token, session, peer, reply, match_revision, management):
    @app.get("/api/v1/waiting", response_model=Display)
    def waiting_get(request: Request):
        session(request)
        return preferences(store, token(request))

    @app.post("/api/v1/waiting", response_model=Display)
    def waiting_post(request: Request, body: Choice):
        session(request)
        match_revision(request, body.revision)
        return preferences(store, token(request), body)

    @app.post("/api/v1/admin/waiting", response_model=management)
    def waiting_admin(request: Request, body: Change):
        session(request)
        match_revision(request, body.revision)
        return reply(change_policy(store, token(request), body, peer(request)))

    @app.get("/api/v1/waiting/packet-runner", response_model=Standings)
    def board_get(request: Request, duration: Literal["60", "180"] = "180"):
        session(request)
        return ranking(store, token(request), duration=int(duration))

    @app.post("/api/v1/waiting/packet-runner", response_model=Standings)
    def board_submit(request: Request, body: Submission):
        session(request)
        return ranking(store, token(request), submission=body)

    @app.post("/api/v1/waiting/packet-runner/{entry}/remove", response_model=Standings)
    def board_remove(
        request: Request, entry: str, duration: Literal["60", "180"] = "180"
    ):
        session(request)
        return ranking(store, token(request), remove=entry, duration=int(duration))

    @app.post("/api/v1/admin/waiting/remove", response_model=management)
    def board_admin(request: Request, body: Removal):
        session(request)
        match_revision(request, body.revision)
        return reply(moderate(store, token(request), body, peer(request)))
