"""Shared trace dependency graph for propagation analysis and selective recovery.

Edges map each event/artifact ID to its immediate dependencies (parents).
The graph describes recorded provenance, not semantic correctness.
"""

from collections import defaultdict, deque


def trace_graph(records):
    """Reject broken evidence instead of treating missing edges as no propagation."""
    edges = {}
    for record in records:
        event_id, parents = record['event_id'], set(record.get('parent_ids', []))
        if event_id in edges or not parents <= edges.keys():
            raise ValueError('Duplicate event or unresolved/forward trace parent')
        edges[event_id] = parents
        artifact = record['data'].get('artifact')
        if artifact:
            if artifact['artifact_id'] in edges or not {s['source_id'] for s in artifact['sources']} <= edges.keys():
                raise ValueError('Duplicate artifact or unresolved artifact source')
            edges[artifact['artifact_id']] = {record['event_id']} | {s['source_id'] for s in artifact['sources']}
    return edges


def downstream_closure(edges, roots):
    """Return roots and all transitively dependent event/artifact IDs.

    Use a graph produced by trace_graph; unknown roots indicate invalid evidence.
    A reverse adjacency index lets us visit each reachable node once.
    """
    affected = set(roots)
    if not affected <= edges.keys():
        raise ValueError('Unknown dependency root')
    if not affected:
        return affected

    children = defaultdict(set)
    for node, parents in edges.items():
        for parent in parents:
            children[parent].add(node)

    pending = deque(affected)
    while pending:
        for child in children[pending.popleft()]:
            if child not in affected:
                affected.add(child)
                pending.append(child)
    return affected