"""Order-independent Disjoint Set Union (DSU) and shortest-path crosswalk solver."""

from __future__ import annotations

from collections import deque
from types import MappingProxyType
from typing import Iterable, Mapping

from steel_grade_query.smelt_dict_store.contracts import (
    CrosswalkEdgeSpec,
    EditionSnapshot,
    GradeSpec,
)
from steel_grade_query.standard_crosswalk.contracts import (
    CrosswalkCluster,
    CrosswalkIndex,
    EquivalenceCandidate,
)


class DeterministicUnionFind:
    """Disjoint Set Union with path compression and deterministic lexicographic roots."""

    def __init__(self, items: Iterable[str]) -> None:
        unique_sorted = sorted(set(items))
        self._parent: dict[str, str] = {item: item for item in unique_sorted}

    def find(self, item: str) -> str:
        if item not in self._parent:
            self._parent[item] = item
            return item
        root = item
        while self._parent[root] != root:
            root = self._parent[root]
        curr = item
        while self._parent[curr] != root:
            nxt = self._parent[curr]
            self._parent[curr] = root
            curr = nxt
        return root

    def union(self, a: str, b: str) -> str:
        ra = self.find(a)
        rb = self.find(b)
        if ra == rb:
            return ra
        # Always attach larger lexicographic root under smaller root for order independence.
        if ra < rb:
            self._parent[rb] = ra
            return ra
        self._parent[ra] = rb
        return rb

    def components(self) -> list[tuple[str, ...]]:
        grouped: dict[str, list[str]] = {}
        for item in sorted(self._parent.keys()):
            root = self.find(item)
            grouped.setdefault(root, []).append(item)
        return [tuple(sorted(members)) for _, members in sorted(grouped.items())]


def elect_canonical_representative(
    members: tuple[str, ...],
    grades: Mapping[str, GradeSpec],
    standard_priority: Mapping[str, int],
) -> str:
    """Elect an order-independent canonical representative using a strict total order.

    Sort key: (standard_priority[std], -yield_mpa, impact_temp_c, -mill_availability, code).
    Because every member has a unique grade code, ties are impossible regardless of edge order.
    """
    if not members:
        raise ValueError("Cannot elect canonical representative from empty cluster")

    def rank_key(code: str) -> tuple[int, float, float, float, str]:
        spec = grades.get(code)
        if spec is None:
            return (999, 0.0, 999.0, 0.0, code)
        std_rank = int(standard_priority.get(spec.standard.upper(), 99))
        return (
            std_rank,
            -round(spec.yield_mpa, 6),
            round(spec.impact_temp_c, 6),
            -round(spec.mill_availability, 6),
            code,
        )

    return min(members, key=rank_key)


def build_crosswalk_index(
    snapshot: EditionSnapshot,
    edges_override: tuple[CrosswalkEdgeSpec, ...] | None = None,
) -> CrosswalkIndex:
    """Build an order-independent CrosswalkIndex from an EditionSnapshot."""
    all_codes = sorted(snapshot.grades.keys())
    dsu = DeterministicUnionFind(all_codes)
    active_edges = edges_override if edges_override is not None else snapshot.edges

    # Canonicalize edge endpoints before union so edge direction or sequence has zero effect.
    canonical_edges = sorted(
        (
            (min(edge.src, edge.dst), max(edge.src, edge.dst))
            for edge in active_edges
            if edge.src in snapshot.grades and edge.dst in snapshot.grades
        )
    )
    for left, right in canonical_edges:
        dsu.union(left, right)

    clusters: list[CrosswalkCluster] = []
    member_to_canonical: dict[str, str] = {}
    member_to_cluster: dict[str, CrosswalkCluster] = {}

    for comp_members in dsu.components():
        rep = elect_canonical_representative(
            members=comp_members,
            grades=snapshot.grades,
            standard_priority=snapshot.standard_priority,
        )
        standards = tuple(
            sorted({snapshot.grades[code].standard for code in comp_members if code in snapshot.grades})
        )
        cluster = CrosswalkCluster(
            cluster_id=f"CLS-{rep}",
            canonical_representative=rep,
            members=comp_members,
            standards_covered=standards,
        )
        clusters.append(cluster)
        for member in comp_members:
            member_to_canonical[member] = rep
            member_to_cluster[member] = cluster

    clusters.sort(key=lambda item: item.canonical_representative)
    return CrosswalkIndex(
        edition_id=snapshot.edition_id,
        edition_hash=snapshot.edition_hash,
        clusters=tuple(clusters),
        member_to_canonical=MappingProxyType(member_to_canonical),
        member_to_cluster=MappingProxyType(member_to_cluster),
    )


def expand_weighted_candidates(
    source_code: str,
    snapshot: EditionSnapshot,
    index: CrosswalkIndex,
) -> tuple[EquivalenceCandidate, ...]:
    """Traverse the undirected crosswalk graph from source_code with deterministic BFS scoring."""
    if source_code not in snapshot.grades:
        return ()
    cluster = index.cluster_of(source_code)
    if cluster is None:
        return ()

    adjacency: dict[str, list[tuple[str, float, float]]] = {}
    for edge in snapshot.edges:
        if edge.src in snapshot.grades and edge.dst in snapshot.grades:
            adjacency.setdefault(edge.src, []).append((edge.dst, edge.confidence, edge.pmi))
            adjacency.setdefault(edge.dst, []).append((edge.src, edge.confidence, edge.pmi))
    for node in adjacency:
        adjacency[node].sort(key=lambda item: (item[0], -item[1], -item[2]))

    # Best (hop_distance, -confidence, -pmi) per reachable node inside the equivalence class.
    best: dict[str, tuple[int, float, float]] = {source_code: (0, 1.0, 3.5)}
    queue: deque[tuple[str, int, float, float]] = deque([(source_code, 0, 1.0, 3.5)])

    while queue:
        node, dist, conf, pmi = queue.popleft()
        for nbr, edge_conf, edge_pmi in adjacency.get(node, ()):
            next_dist = dist + 1
            next_conf = conf * edge_conf
            next_pmi = min(pmi, edge_pmi) if dist > 0 else edge_pmi
            prev = best.get(nbr)
            if prev is None or (
                next_dist < prev[0]
                or (next_dist == prev[0] and (next_conf, next_pmi) > (prev[1], prev[2]))
            ):
                best[nbr] = (next_dist, next_conf, next_pmi)
                queue.append((nbr, next_dist, next_conf, next_pmi))

    candidates: list[EquivalenceCandidate] = []
    for member in cluster.members:
        spec = snapshot.grades[member]
        hop, path_conf, path_pmi = best.get(member, (99, 0.5, 1.0))
        candidates.append(
            EquivalenceCandidate(
                code=member,
                standard=spec.standard,
                alloy_family=spec.alloy_family,
                canonical_representative=cluster.canonical_representative,
                hop_distance=hop,
                path_confidence=path_conf,
                edge_pmi=path_pmi,
            )
        )

    candidates.sort(key=lambda c: (c.hop_distance, -round(c.path_confidence, 6), c.code))
    return tuple(candidates)
