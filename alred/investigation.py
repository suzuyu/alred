"""Read-only investigation over an already authorized, sanitized evidence page."""

from dataclasses import dataclass, field

from .ospf_review import compare

MAX_STEPS = 5
OSPF_CURRENT = frozenset({
    "show running-config", "show ip ospf neighbors",
    "show ip ospf interface", "show lldp neighbors detail",
})
OSPF_EARLIER = frozenset({"show running-config", "show ip ospf neighbors"})


class RepeatedRead(ValueError):
    """A second request for the same approved evidence and search."""


def comparison_priority(period, command):
    if period == "current" and command in OSPF_CURRENT:
        return 0
    if period == "earlier" and command in OSPF_EARLIER:
        return 1
    return 2


@dataclass
class Investigation:
    """Ephemeral state. Never open a file or accept a model-supplied resource name."""

    documents: dict
    context: dict
    rounds: list[list[int]] = field(default_factory=list)
    # Only for the current exchange. Never persist these as evidence handles.
    citation_refs: dict[str, str] = field(default_factory=dict, init=False, repr=False)

    def citation_rows(self, items):
        rows = []
        refs = {}
        for i, item in enumerate(items, 1):
            key = f"R{i}"
            refs[key] = item["row_ref"]
            rows.append({k: v for k, v in item.items() if k != "materials"} | {"row_ref": key})
        self.citation_refs = refs
        return rows

    @classmethod
    def approved(cls, data):
        materials = data["items"][0]["materials"]
        context = data["evidence_slice"]["investigation"]
        if context.get("scoped"):
            from .investigation_tools import ScopedInvestigation

            return ScopedInvestigation(materials["秘密値除去版"], context)
        return cls(materials["秘密値除去版"], context)

    @property
    def catalog(self):
        return dict(enumerate(sorted(self.documents), 1))

    @property
    def seen(self):
        return {i for group in self.rounds for i in group}

    def select(self, ids):
        if (
            not ids
            or len(ids) > 64
            or len(self.rounds) >= MAX_STEPS - 1
            or any(type(i) is not int for i in ids)
            or not set(ids) <= self.catalog.keys()
        ):
            raise ValueError("Invalid evidence request")
        if len(set(ids)) != len(ids) or self.seen.intersection(ids):
            raise RepeatedRead("Repeated evidence request")
        self.rounds.append(list(ids))

    def read(self, ids):
        """Validate the model choice first, then complete the approved OSPF comparison."""
        self.select(ids)
        if len(self.rounds) != 1 or self.context["focus"] != "ospf":
            return
        picked = self.rounds[0]
        priority = {}
        for i, title in self.catalog.items():
            period, _, cmd = self.context["records"][title]
            rank = comparison_priority(period, cmd)
            if rank < 2 and i not in picked:
                priority[i] = rank
        picked.extend(sorted(priority, key=priority.get)[:64 - len(picked)])

    def review(self):
        if self.context["focus"] != "ospf":
            return [], []
        seen = self.seen
        # A model must not omit a contradictory record to obtain a proposed change.
        records = self.context["records"]
        pending = [
            i
            for i, title in self.catalog.items()
            if i not in seen
            and records[title][0] in ("current", "earlier")
            and records[title][2] in OSPF_CURRENT
        ]
        facts, repairs = compare(
            [
                (i, records[title], self.documents[title])
                for i, title in self.catalog.items()
                if i in seen
            ],
            self.context["complete"],
        )
        if pending:
            facts.append(
                dict(
                    evidence=[],
                    lines=["比較に必要な未読資料　" + "、".join(map(str, pending))],
                )
            )
            repairs = []
        return facts, repairs

    def packet(self):
        facts, repairs = self.review()
        seen = self.seen
        return dict(
            catalog=self.catalog,
            remaining=sorted(self.catalog.keys() - seen),
            excerpts={
                i: self.documents[t] for i, t in self.catalog.items() if i in seen
            },
            comparisons=facts,
            candidates=[r["reason"] for r in repairs],
            final=len(self.rounds) == MAX_STEPS - 1
            or len(self.seen) == len(self.documents),
        )

    def report(self, repair):
        facts, candidates = self.review()
        if not self.rounds or not 0 <= repair <= len(candidates):
            raise ValueError("Unverified repair")
        names = self.catalog
        return dict(
            version=1,
            rounds=[[names[i] for i in ids] for ids in self.rounds],
            references={str(i): names[i] for i in sorted(self.seen)},
            facts=facts,
            repair=candidates[repair - 1] if repair else None,
        )
