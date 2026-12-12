"""Bounded aligned pages for sanitized, fixed-generation log comparison."""

from difflib import SequenceMatcher


def page(left, right, *, offset=0, limit=500):
    if (
        type(offset) is not int
        or offset < 0
        or type(limit) is not int
        or not 1 <= limit <= 500
    ):
        raise ValueError("比較ページの範囲を確認してください。")
    a, b = left.splitlines(), right.splitlines()
    rows, total, changes = [], 0, []
    for kind, i, stop_i, j, stop_j in SequenceMatcher(
        None, a, b, autojunk=True
    ).get_opcodes():
        count = max(stop_i - i, stop_j - j)
        if kind != "equal":
            changes.append(total)
        for k in range(max(0, offset - total), min(count, offset + limit - total)):
            rows.append(
                dict(
                    kind=kind,
                    left_line=i + k + 1 if i + k < stop_i else None,
                    right_line=j + k + 1 if j + k < stop_j else None,
                    left=a[i + k] if i + k < stop_i else None,
                    right=b[j + k] if j + k < stop_j else None,
                )
            )
        total += count
    return dict(
        rows=rows,
        offset=offset,
        total=total,
        limit=limit,
        next_offset=offset + limit if offset + limit < total else None,
        changes=changes[:2000],
        changes_truncated=len(changes) > 2000,
    )
