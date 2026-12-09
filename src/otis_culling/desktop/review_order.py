"""Read-only presentation order, including direct comparison context for filtered rows."""
from collections import defaultdict

from ..core import needs_review


def capture_key(record):
    asset = record.asset
    return (asset.captured_at or float("inf"), asset.path.name.casefold(), asset.asset_id)


def review_order(records, accept=lambda record: True, *, include_context=True):
    by_id = {r.asset.asset_id: r for r in records}
    chronology = sorted(by_id, key=lambda key: capture_key(by_id[key]))
    edges = defaultdict(dict)
    scenes = defaultdict(list)
    priority = {}

    def link(a, b, kind):
        if a in by_id and b in by_id and a != b:
            edges[a][b] = edges[b][a] = min(kind, edges[a].get(b, kind))

    for key in chronology:
        row = by_id[key]
        rel = row.quality_evidence.get("burst_v3", {})
        rep = rel.get("representative_id")
        if rep in by_id:
            priority[rep] = 0
            link(rep, key, 0)
        link(key, rel.get("peer_id"), 2)
        plan = row.quality_evidence.get("merge_plan_v3") or {}
        base = plan.get("base")
        if base in by_id:
            priority.setdefault(base, 1)
            for pair in plan.get("assignments", ()):
                link(base, pair.get("donor"), 1)
        if row.decision.group_id:
            scenes[row.decision.group_id].append(key)
    members = {k for k in chronology if accept(by_id[k])}
    context = {other for k in members for other in edges[k] if other not in members} if include_context else set()
    # Provisional and historical scene-only photos still form a contiguous scene.
    for sequence in scenes.values():
        for a, b in zip(sequence, sequence[1:]):
            link(a, b, 3)

    remaining = members | context
    groups = []
    for first in chronology:
        if first not in remaining:
            continue
        component = set()
        stack = [first]
        remaining.remove(first)
        while stack:
            key = stack.pop()
            component.add(key)
            for other in edges[key]:
                if other in remaining:
                    remaining.remove(other)
                    stack.append(other)
        # Start each relationship at its representative or base. Cross-scene
        # links are weaker than direct comparison evidence.
        ordered = []
        for start in sorted(component, key=lambda k: (priority.get(k, 2), capture_key(by_id[k]))):
            if start not in component:
                continue
            stack = [start]
            while stack:
                key = stack.pop()
                if key not in component:
                    continue
                component.remove(key)
                ordered.append(key)
                neighbors = [(kind, priority.get(n, 2), capture_key(by_id[n]), n)
                             for n, kind in edges[key].items() if n in component and kind < 3]
                stack.extend(t[-1] for t in sorted(neighbors, reverse=True))
        groups.extend(ordered)
    return [by_id[k] for k in groups], context

def next_unresolved_id(queue, anchor_id, lookup):
    """Follow the original ID queue after a committed decision, without wrapping."""
    queue=tuple(queue)
    if anchor_id not in queue:
        return None
    for key in queue[queue.index(anchor_id)+1:]:
        row=lookup(key)
        if row is not None and row.status=="OK" and needs_review(row):
            if row.quality_evidence.get("burst_v3", {}).get("state")!="PROVISIONAL":
                return key
    return None


def first_ready_review(records):
    for record in sorted(records, key=capture_key):
        if needs_review(record) and record.quality_evidence.get("burst_v3", {}).get("state") != "PROVISIONAL":
            return record
    return None
