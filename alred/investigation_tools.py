"""Read-only tools over one sealed investigation. No storage or transport access."""

from collections import Counter
from dataclasses import dataclass, field

from .investigation import Investigation, MAX_STEPS, OSPF_CURRENT, RepeatedRead


@dataclass
class ScopedInvestigation(Investigation):
    # Indexes are private to this question. Never persist provider search text.
    requests: set = field(default_factory=set)
    hits: dict = field(default_factory=dict)
    partial: set = field(default_factory=set)
    filtered: set = field(default_factory=set)
    trace: list = field(default_factory=list)

    supplement_round: int | None = None
    answer_only: bool = False
    last_packet: dict | None = field(default=None, init=False, repr=False)

    def complete_missing(self, unknown):
        """One bounded read, only after a valid final answer identifies gaps."""
        if self.answer_only or self.supplement_round or not self.rounds or len(self.rounds) >= MAX_STEPS - 1:
            return False
        text = unknown.strip().casefold().rstrip("。.")
        if text in {
            "", "なし", "特になし", "ありません", "none", "n/a", "不明点なし",
            "不足なし", "未確認事項なし", "不足資料なし",
        }:
            return False
        # A search at the read limit can leave its counterpart unread.
        # Automatically pairing it again would expand the original search.
        skip = self.seen
        for pair in self.pairs():
            if self.filtered.intersection(pair):
                skip.update(pair)
        unseen = [
            (i, self.context["records"][title])
            for i, title in self.catalog.items() if i not in skip
        ]
        if not unseen:
            return False
        # Prefer the host or command the model named. Do not interpret it as a query.
        def priority(item):
            _, (_, host, command) = item
            words = command.casefold().split()
            return (host.casefold() not in text, not any(w in text for w in words if w not in {"show", "ip"}))

        self.read([i for i, _ in sorted(unseen, key=priority)[:8]])
        self.supplement_round = len(self.rounds)
        return True

    def pairs(self):
        index = {
            tuple(self.context["records"][title]): i
            for i, title in self.catalog.items()
        }
        for (period, host, command), current in index.items():
            older = index.get(("earlier", host, command))
            if period == "current" and older:
                yield older, current

    def read(self, ids, search=""):
        if (
            not isinstance(search, str)
            or len(search) > 80
            or search
            and (not search.strip() or not search.isprintable())
        ):
            raise ValueError("Invalid search")
        term = search.strip().casefold()
        if (
            not ids
            or len(ids) > 64
            or any(type(i) is not int or i not in self.catalog for i in ids)
            or len(self.rounds) >= MAX_STEPS - 1
        ):
            raise ValueError("Invalid evidence request")
        if self.answer_only or len(set(ids)) != len(ids):
            raise RepeatedRead("Repeated evidence request")
        if any((i, term) in self.requests for i in ids):
            # No partial execution of a mixed request, even for its new IDs.
            raise RepeatedSelection("Already read in an earlier round")
        if not self.rounds and not term:
            super().read(ids)
        else:
            self.rounds.append(list(ids))
        picked = self.rounds[-1]
        for older, current in self.pairs():
            if len(picked) >= 64:
                break
            if (older in picked) != (current in picked):
                other = older if current in picked else current
                if (other, term) not in self.requests:
                    picked.append(other)
        names = self.catalog
        for i in picked:
            self.requests.add((i, term))
            lines = self.documents[names[i]]
            if term:
                matches = [n for n, line in enumerate(lines) if term in line.casefold()]
                # Include adjacent lines without interpreting patterns or commands.
                self.hits[i] = sorted(
                    {
                        j
                        for n in matches
                        for j in (n - 1, n, n + 1)
                        if 0 <= j < len(lines)
                    }
                )
                self.filtered.add(i)
            else:
                self.hits[i] = range(len(lines))
                self.filtered.discard(i)
        self.trace.append({})
        self.last_packet = None

    def core(self, i):
        if self.context["focus"] != "ospf":
            return False
        period, _, command = self.context["records"][self.catalog[i]]
        return period in {"current", "earlier"} and command in OSPF_CURRENT

    def differences(self):
        # Include a bounded sample even if long common prefixes hide the change.
        # Never save these free-text examples in the report.
        examples = {}
        names = self.catalog
        for older, current in self.pairs():
            if not {older, current} <= self.seen or self.filtered.intersection(
                (older, current)
            ):
                continue
            for i, j in ((older, current), (current, older)):
                available = Counter(self.documents[names[j]])
                changed = []
                for n, line in enumerate(self.documents[names[i]], 1):
                    if available[line]:
                        available[line] -= 1
                    elif line.strip() and len(line.encode()) <= 256:
                        changed.append([n, line])
                        if len(changed) == 3:
                            break
                if changed:
                    examples[i] = changed
            if len(examples) >= 8:
                break
        return examples

    def review(self, *, include_counts=True):
        limited = self.partial | self.filtered
        if any(self.core(i) for i in limited):
            facts, repairs = (
                [
                    dict(
                        evidence=sorted(limited),
                        lines=[
                            "比較資料に検索結果または省略があります。復元案は提示しません。"
                        ],
                    )
                ],
                [],
            )
        else:
            facts, repairs = super().review()
        if not include_counts:
            return facts, repairs
        names = self.catalog
        for older, current in self.pairs():
            if not {older, current} <= self.seen or len(facts) >= 16:
                continue
            if self.filtered.intersection((older, current)):
                continue
            before, after = (
                Counter(self.documents[names[i]]) for i in (older, current)
            )
            added, removed = (after - before).total(), (before - after).total()
            _, host, command = self.context["records"][names[current]]
            facts.append(
                dict(
                    evidence=[older, current],
                    lines=[
                        f"{host} ／ {command}　過去 → 今回の許可範囲（省略前・行順を除く）　追加 {added} 行、消失 {removed} 行"
                    ],
                )
            )
        return facts, repairs

    def packet(self, limit=None, *, preserve_core=False, compact=False):
        if self.answer_only:
            # A shorter answer prompt must not bring back previously clipped
            # lines, or authorize a new repair that the model has never seen.
            return self.last_packet | {"final": True}
        names = self.catalog
        excerpts = {}
        self.partial.clear()
        for i, indexes in self.hits.items():
            lines = self.documents[names[i]]
            end = None if preserve_core and self.core(i) else limit
            chosen = indexes[:end]
            if len(chosen) < len(indexes):
                self.partial.add(i)
            excerpts[i] = (
                [f"{n + 1} {lines[n]}" for n in chosen]
                if i in self.filtered
                else lines[:end]
            )
        facts, repairs = self.review(include_counts=not compact)
        if self.rounds:
            self.trace[-1] = {
                str(i): dict(
                    lines=len(excerpts[i]),
                    search=i in self.filtered,
                    clipped=i in self.partial,
                )
                for i in self.rounds[-1]
            }
        # A scoped question has one current and at most one supplemental
        # result, both single-page. Keep the full titles in the local report.
        catalog = names
        if compact:
            catalog = {}
            for i, title in names.items():
                period, host, command = self.context["records"][title]
                prefix = "" if period == "current" else "補足 "
                catalog[i] = f"{prefix}{host} {command}"
        self.last_packet = dict(
            catalog=catalog,
            earlier=[
                i
                for i, t in names.items()
                if self.context["records"][t][0] == "earlier"
            ],
            remaining=sorted(i for i in names if (i, "") not in self.requests),
            unread=sorted(names.keys() - self.seen),
            excerpts=excerpts,
            searched=sorted(self.filtered),
            clipped=sorted(self.partial),
            unavailable=self.context["unavailable"],
            comparisons=facts,
            differences=self.differences() if limit is None or limit > 1 else {},
            candidates=[r["reason"] for r in repairs],
            final=len(self.rounds) >= MAX_STEPS - 1
            or (len(self.seen) == len(names) and not (self.partial or self.filtered)),
        )
        return self.last_packet

    def report(self, repair):
        report = super().report(repair)
        if self.answer_only:
            report["repeated_read"] = True
        if self.partial and not self.filtered and any(self.core(i) for i in self.partial):
            # Use only approved, already selected documents. Never replace
            # model-facing comparisons or lift the repair ban on partial input.
            facts, _ = super().review()
            report["local_facts"] = [fact for fact in facts if fact["evidence"]]
        return dict(
            report,
            version=2,
            reads=self.trace,
            clipped=sorted(self.partial),
            searched=sorted(self.filtered),
            **({"supplement_round": self.supplement_round} if self.supplement_round else {}),
            unread=len(self.documents) - len(self.seen),
            unavailable=self.context["unavailable"],
            missing_reasons=self.context.get("missing_reasons", {}),
        )


class RepeatedSelection(RepeatedRead):
    """Valid scoped request overlapping an earlier selection."""
