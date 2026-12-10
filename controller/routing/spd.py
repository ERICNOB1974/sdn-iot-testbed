import math

import networkx as nx

from controller.routing.base import RoutingAlgorithm
from controller.routing.decision import RoutingDecision


class SPDRouting(RoutingAlgorithm):
    name = "spd"

    def compute(self, graph, context):
        source, destination = context.source, context.destination
        if source not in graph or destination not in graph:
            raise nx.NetworkXNoPath(f"No SPD path from {source} to {destination}")

        usable = nx.DiGraph()
        usable.add_nodes_from(graph)
        for start, end, edge in graph.edges(data=True):
            delay = edge.get("metrics", {}).get("delay_ms")
            if (
                isinstance(delay, (int, float))
                and not isinstance(delay, bool)
                and math.isfinite(delay)
                and delay >= 0
            ):
                usable.add_edge(start, end, delay_ms=delay)

        path = [source]
        cost = 0.0
        current = source

        while current != destination:
            neighbors = list(usable.successors(current))
            # A candidate must reach the destination without revisiting this hop.
            delays = {node: usable[current][node]["delay_ms"] for node in neighbors}
            usable.remove_node(current)
            reachable = nx.ancestors(usable, destination) | {destination}
            candidates = reachable.intersection(neighbors)
            if not candidates:
                raise nx.NetworkXNoPath(f"No SPD path from {source} to {destination}")

            current = min(candidates, key=lambda node: (delays[node], node))
            cost += delays[current]
            path.append(current)

        return RoutingDecision(path=path, cost=cost)
