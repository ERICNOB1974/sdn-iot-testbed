import math
from fractions import Fraction

import networkx as nx

from controller.routing.base import RoutingAlgorithm
from controller.routing.decision import RoutingDecision


class LARACRouting(RoutingAlgorithm):
    name = "larac"

    @staticmethod
    def _valid_metric(value):
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value >= 0
        )

    def compute(self, graph, context):
        source, destination = context.source, context.destination
        if source not in graph or destination not in graph:
            raise nx.NetworkXNoPath(f"No LARAC path from {source} to {destination}")

        spec = context.flow_spec
        max_delay = spec.qos.get("max_delay_ms") if spec is not None else None
        if not self._valid_metric(max_delay):
            raise nx.NetworkXNoPath("LARAC requires a valid max_delay_ms")
        delay_limit = Fraction(str(max_delay))

        usable = nx.DiGraph()
        usable.add_nodes_from(graph)
        for start, end, edge in graph.edges(data=True):
            metrics = edge.get("metrics", {})
            cost = metrics.get("routing_cost")
            delay = metrics.get("delay_ms")
            if self._valid_metric(cost) and self._valid_metric(delay):
                usable.add_edge(
                    start,
                    end,
                    cost=Fraction(str(cost)),
                    delay=Fraction(str(delay)),
                )

        def shortest_path(weight):
            return nx.dijkstra_path(usable, source, destination, weight=weight)

        def path_metrics(path):
            edges = [usable[a][b] for a, b in zip(path, path[1:])]
            return sum(edge["cost"] for edge in edges), sum(
                edge["delay"] for edge in edges
            )

        def decision(path, cost, delay):
            return RoutingDecision(
                path=path,
                cost=float(cost),
                metadata={"delay_ms": float(delay)},
            )

        cost_path = shortest_path("cost")
        cost_c, delay_c = path_metrics(cost_path)
        if delay_c <= delay_limit:
            return decision(cost_path, cost_c, delay_c)

        delay_path = shortest_path("delay")
        cost_d, delay_d = path_metrics(delay_path)
        if delay_d > delay_limit:
            raise nx.NetworkXNoPath(
                f"No LARAC path satisfies max_delay_ms from {source} to {destination}"
            )

        while True:
            multiplier = (cost_c - cost_d) / (delay_d - delay_c)
            path = shortest_path(
                lambda _a, _b, edge: edge["cost"] + multiplier * edge["delay"]
            )
            cost, delay = path_metrics(path)

            if cost + multiplier * delay == cost_c + multiplier * delay_c:
                return decision(delay_path, cost_d, delay_d)

            if delay <= delay_limit:
                delay_path, cost_d, delay_d = path, cost, delay
            else:
                cost_path, cost_c, delay_c = path, cost, delay
