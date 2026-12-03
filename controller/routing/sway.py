import math

# Nuevo: deque permite atender primero los flujos que llegaron antes dentro de cada grupo
from collections import Counter, deque
from itertools import islice

import networkx as nx  # NetworkX nos da shortest paths para generar candidatos de ruta

from controller.routing.base import RoutingAlgorithm
from controller.routing.decision import RoutingDecision


class SwayRouting(RoutingAlgorithm):
    name = "sway"
    decision_policy = (
        "sticky"  # Una vez elegida una ruta, la reutilizamos para ese flujo
    )
    # Nuevo: el controlador junta los flujos que llegan durante una ventana corta.
    scheduling_mode = "batch"

    # Nuevo: c1 y c2 indican cuántos flujos DS y LS se atienden por turno.
    def __init__(
        self, k=10, alpha=1.0, beta=1.0, c1=1, c2=1, rmax=None, best_effort=True,
        use_measured_metrics=True,
    ):
        # k es la cantidad máxima de caminos que vamos a mirar
        if isinstance(k, bool) or not isinstance(k, int) or k < 1:
            raise ValueError("SWAY requiere k entero positivo")
        self.k = k

        # Nuevo: alfa suma un costo por enlace en DS y beta hace lo mismo en LS
        self.alpha = self._number(alpha)
        self.beta = self._number(beta)
        if self.alpha is None or self.beta is None:
            raise ValueError("SWAY requiere alpha y beta finitos no negativos")

        # Nuevo: cada grupo debe poder atender al menos un flujo en su turno
        for name, priority in (("c1", c1), ("c2", c2)):
            if type(priority) is not int or priority < 1:
                raise ValueError("SWAY requiere {} entero positivo".format(name))
        self.c1 = c1
        self.c2 = c2

        # Nuevo: rmax indica el límite de reglas cuando el controlador no lo configura
        if rmax is not None and (type(rmax) is not int or rmax < 0):
            raise ValueError("SWAY requiere rmax entero no negativo")
        self.rmax = rmax
        self._rules_used = Counter()

        # Nuevo: la sección 5.4.3 permite seguir enviando si no se cumple QoS
        # Con best_effort=False se aplica solo la búsqueda estricta del Algoritmo 1
        self.best_effort = best_effort
        self.use_measured_metrics = use_measured_metrics

        # _reserved guarda cuánto ancho de banda ya reservamos en cada enlace
        # Esto sirve para no agarrar siempre los mismos enlaces sin considerar carga previa
        self._reserved = {}

        # _decisions guarda la ruta ya elegida para un flujo concreto
        self._decisions = {}
        self._standalone_flows = set()

    @staticmethod
    def _number(value):
        # Convertimos strings y numeros a float, pero si no son válidos devolvemos None
        if value is None or isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return number if math.isfinite(number) and number >= 0 else None

    @staticmethod
    def _traffic_class(context):
        # Nuevo: usamos la clase que entrega el clasificador. En este testbed
        # viene de application.class o application.type y, si falta, usamos DS.
        if "traffic_class" in context.metadata:
            return context.metadata["traffic_class"], context.metadata["classification"]
        application = context.flow_spec.application if context.flow_spec else {}
        kind = application.get("class", application.get("type"))
        if isinstance(kind, str) and kind.lower() in ("ds", "ls"):
            return kind.lower(), "declared"
        return "ds", "default_ds"

    def compute(self, graph, context):
        # Nuevo: PacketIn sigue pudiendo pedir una ruta para un solo flujo.
        return self._route_flow(graph, context, Counter())

    def compute_plan(self, graph, contexts):
        # Nuevo: separamos los flujos por clase y guardamos su posición para
        # devolver las decisiones en el mismo orden en que llegaron.
        queues = {"ds": deque(), "ls": deque()}
        for index, context in enumerate(contexts):
            kind, _ = self._traffic_class(context)
            queues[kind].append((index, context))
        decisions = [None] * sum(len(queue) for queue in queues.values())

        # Nuevo: contamos las reglas del lote que el controlador aún no instaló.
        pending_rules = Counter()
        while queues["ds"] or queues["ls"]:
            for kind, quota in (("ds", self.c1), ("ls", self.c2)):
                queue = queues[kind]
                # Nuevo: atendemos hasta c1 flujos DS y luego hasta c2 flujos LS.
                for _ in range(min(quota, len(queue))):
                    index, context = queue.popleft()
                    decisions[index] = self._route_flow(graph, context, pending_rules)
        return decisions

    def release(self, flow):
        # Nuevo: al expirar la ruta, devolvemos su reserva en cada enlace.
        key = flow.key()
        decision = self._decisions.pop(key, None)
        if decision is None:
            return
        # Nuevo: si SWAY llevaba la cuenta de las reglas, devuelve también esos lugares.
        if key in self._standalone_flows:
            self._standalone_flows.remove(key)
            self._rules_used.subtract(decision.path[:-1])
        reserved = decision.metadata["reserved_bandwidth_mbps"]
        if reserved is not None:
            for edge in zip(decision.path, decision.path[1:]):
                total = self._reserved[edge]
                if total <= reserved or math.isclose(total, reserved, rel_tol=1e-12):
                    self._reserved.pop(edge)
                else:
                    self._reserved[edge] = total - reserved

    def _link_graph(self, graph, context, kind):
        # Nuevo: armamos el grafo con los costos de la clase que estamos atendiendo.
        work = nx.DiGraph()
        work.add_nodes_from(graph.nodes())
        for source, target, data in graph.edges(data=True):
            metrics = dict(data.get("metrics", {}))
            if self.use_measured_metrics and context.network_state is not None:
                metrics.update(context.network_state.get_link_metrics(source, target))

            # Nuevo: preferimos las mediciones cuando existen y usamos el perfil si faltan.
            delay = self._number(
                metrics.get("measured_delay_ms", metrics.get("delay_ms"))
            )
            loss = self._number(
                metrics.get("measured_loss_percent", metrics.get("loss_percent"))
            )
            # Nuevo: -log(1 - pérdida) convierte el producto de probabilidades
            # de éxito en una suma de costos. Al perder el 100 %, el costo es infinito.
            loss_cost = None
            if loss is not None and loss <= 100:
                loss_cost = math.inf if loss == 100 else -math.log1p(-loss / 100)

            # Nuevo: el ancho de banda libre es la capacidad menos lo ya reservado (Ec. 6).
            capacity = self._number(metrics.get("bandwidth_mbps"))
            available = (
                None
                if capacity is None
                else capacity - self._reserved.get((source, target), 0.0)
            )

            # Nuevo: Yen ordena de menor a mayor. Para LS usamos el negativo
            # de la ecuación 7b, tal como se minimiza en la ecuación 8a.
            metric = delay if kind == "ds" else loss_cost
            penalty = self.alpha if kind == "ds" else self.beta
            # Nuevo: un enlace LS que pierde todos los paquetes no tiene costo finito.
            if metric is None or not math.isfinite(metric + penalty):
                continue
            work.add_edge(
                source,
                target,
                weight=metric + penalty,
                delay=delay,
                loss_cost=loss_cost,
                available=available,
            )
        return work

    def _remaining_rules(self, context, switch, pending_rules):
        # Nuevo: usamos los lugares libres informados por el controlador.
        manager = context.rule_capacity
        if manager is None:
            return None if self.rmax is None else self.rmax - self._rules_used[switch]

        # Nuevo: restamos también las reglas elegidas en el lote actual.
        remaining = manager.get_remaining(switch)
        if remaining is None and self.rmax is not None:
            remaining = self.rmax - manager.get_used(switch)
        return None if remaining is None else remaining - pending_rules[switch]

    @staticmethod
    def _exceeds(value, limit):
        # Nuevo: evitamos rechazar valores iguales por un error de redondeo.
        return value > limit and not math.isclose(value, limit, rel_tol=1e-12)

    def _path_qos(self, work, path, context, limits, pending_rules):
        # Nuevo: sumamos retardos y calculamos la pérdida de punta a punta
        # como uno menos la probabilidad de que el paquete llegue por todos los enlaces.
        edges = [work[a][b] for a, b in zip(path, path[1:])]
        delays = [edge["delay"] for edge in edges]
        losses = [edge["loss_cost"] for edge in edges]
        delay = None if None in delays else sum(delays)
        loss = None if None in losses else -100 * math.expm1(-sum(losses))

        # Nuevo: para ambos tipos se revisan retardo, pérdida y ancho de banda.
        violations = []
        for field, value in (("max_delay_ms", delay), ("max_loss_percent", loss)):
            limit = limits[field]
            if limit is not None and (value is None or self._exceeds(value, limit)):
                violations.append(field)
        demand = limits["min_bandwidth_mbps"]
        if demand is not None and any(
            edge["available"] is None or self._exceeds(demand, edge["available"])
            for edge in edges
        ):
            violations.append("min_bandwidth_mbps")

        # Nuevo: la ecuación 4 cuenta una regla en el switch que envía por
        # cada enlace. El último switch no envía por un enlace entre switches.
        remaining = [
            self._remaining_rules(context, switch, pending_rules)
            for switch in path[:-1]
        ]
        if any(value is not None and value < 1 for value in remaining):
            violations.append("rule_capacity")
        # Nuevo: el testbed también instala una regla de salida hacia el host.
        # La comprobamos aparte cuando el controlador administra las reglas.
        if context.rule_capacity is not None:
            destination_slots = self._remaining_rules(context, path[-1], pending_rules)
            remaining.append(destination_slots)
            if destination_slots is not None and destination_slots < 1:
                if "rule_capacity" not in violations:
                    violations.append("rule_capacity")
        return delay, loss, None in remaining, violations

    def _route_flow(self, graph, context, pending_rules):
        # Leemos la especificación del flujo y los requisitos QoS del experimento
        spec = context.flow_spec
        qos = spec.qos if spec is not None else {}
        traffic_class, classification = self._traffic_class(context)

        # Nuevo: registramos la clase efectiva y los límites que se pudieron comprobar.
        metadata = {
            "traffic_class": traffic_class,
            "k": self.k,
            "alpha": self.alpha,
            "beta": self.beta,
            "classification": classification,
            "unchecked_constraints": [],
        }

        # Nuevo: ambos tipos aceptan los mismos límites, incluida la pérdida en porcentaje.
        limits = {}
        for field in ("max_delay_ms", "max_loss_percent", "min_bandwidth_mbps"):
            limits[field] = self._number(qos.get(field))
            if field in qos and (
                limits[field] is None
                or (field == "max_loss_percent" and limits[field] > 100)
            ):
                return RoutingDecision(
                    admitted=False,
                    metadata=dict(metadata, reason="invalid_qos:" + field),
                )
            if field not in qos:
                metadata["unchecked_constraints"].append(field)

        # La clave del flujo sirve para reutilizar la misma decisión si ya se calculó antes
        flow_key = context.flow.key() if context.flow is not None else None
        if flow_key is not None and flow_key in self._decisions:
            return self._decisions[flow_key]

        work = self._link_graph(graph, context, traffic_class)
        candidates = []
        rejected = []
        best_effort_path = None
        chosen = None

        try:
            # Nuevo: primero se ordenan los caminos por costo con Yen.
            # Las comprobaciones de QoS se aplican después, a esos K caminos.
            paths = nx.shortest_simple_paths(
                work, context.source, context.destination, weight="weight"
            )
            for path in islice(paths, self.k):
                candidates.append(path)
                delay, loss, missing_rules, violations = self._path_qos(
                    work, path, context, limits, pending_rules
                )
                result = (path, delay, loss, missing_rules, violations)
                if not violations:
                    # Nuevo: el primer camino que cumple QoS gana por tener menor costo.
                    chosen = result
                    break

                rejected.append({"path": path, "violations": violations})
                # Nuevo: guardamos el primer camino que se podría instalar.
                # Aun en best effort tiene que haber lugar para las reglas.
                if best_effort_path is None and "rule_capacity" not in violations:
                    best_effort_path = result

        except (nx.NetworkXNoPath, nx.NodeNotFound):
            # Si no hay ruta o faltan nodos, devolvemos rechazo con el contexto del intento.
            pass

        # Nuevo: si falla QoS, usamos el camino instalable de menor costo
        # entre los que revisamos. El paper no fija cómo elegir este camino.
        if chosen is None and self.best_effort:
            chosen = best_effort_path
        if chosen is None:
            return RoutingDecision(
                admitted=False,
                candidates=candidates,
                metadata=dict(
                    metadata,
                    qos_satisfied=False,
                    reason="no_feasible_path_within_k_or_missing_metrics",
                    rejected_candidates=rejected,
                ),
            )

        # Nuevo: guardamos la pérdida y los requisitos incumplidos en la decisión.
        path, delay, loss, missing_rules, violations = chosen
        if missing_rules:
            metadata["unchecked_constraints"].append("rule_capacity")
        cost = sum(work[a][b]["weight"] for a, b in zip(path, path[1:]))
        demand = limits["min_bandwidth_mbps"]
        reserved = None if "min_bandwidth_mbps" in violations else demand
        decision = RoutingDecision(
            path=path,
            cost=cost,
            candidates=candidates,
            metadata=dict(
                metadata,
                delay_ms=delay,
                loss_percent=loss,
                reserved_bandwidth_mbps=reserved,
                bandwidth_demand_mbps=demand,
                cost=cost,
                qos_satisfied=not violations,
                routing_mode="best_effort" if violations else "qos",
                reason="qos_violation_best_effort"
                if violations
                else "first_feasible_path",
                violations=violations,
            ),
        )

        # Nuevo: reservamos la banda pedida solo cuando cabe en todos los enlaces.
        if reserved is not None:
            for edge in zip(path, path[1:]):
                self._reserved[edge] = self._reserved.get(edge, 0.0) + reserved

        # Nuevo: contamos las reglas del lote hasta que el controlador las instale.
        # Si no hay controlador, guardamos el consumo para la próxima llamada.
        rules = self._rules_used if context.rule_capacity is None else pending_rules
        # Nuevo: el controlador instala una regla también en el switch de destino.
        rules.update(path[:-1] if context.rule_capacity is None else path)

        # Guardamos la decisión para ese flujo, si hay identidad disponible.
        if flow_key is not None:
            self._decisions[flow_key] = decision
            if context.rule_capacity is None:
                self._standalone_flows.add(flow_key)
        return decision
