import argparse
from collections import Counter
import json
import math
from pathlib import Path

import yaml

PAPER_PERCENT_BY_ALGORITHM = {
    "sway": {100: 0.0, 500: 2.0, 1000: 2.5, 1500: 2.5, 2000: 22.0},
    "spd": {100: 7.0, 1500: 38.0},
}


def summarize(run_dir):
    metadata = json.loads((run_dir / "metadata.json").read_text())
    if metadata["status"] != "success":
        raise ValueError(
            "La corrida falló. Consultá metadata.json para ver el error de ejecución."
        )
    config = yaml.safe_load((run_dir / "resolved_config.yaml").read_text())
    flows = config["traffic"]["config"]["flows"]
    algorithm = metadata["routing_algorithm"]
    paper_percent = PAPER_PERCENT_BY_ALGORITHM.get(algorithm, {}).get(len(flows))
    if (
        config["topology"]["definition"] != "topologies/definitions/goodnet.yaml"
        or paper_percent is None
    ):
        raise ValueError(
            "Se requiere Goodnet con SPD a 100 o 1500 flujos, o SWAY a 100, 500, 1000, 1500 o 2000."
        )

    host_ips = {host["name"]: host["ip"] for host in config["topology"]["hosts"]}
    planned = {
        (
            host_ips[flow["source"]],
            host_ips[flow["destination"]],
            flow["traffic"]["ip_protocol"],
            flow["traffic"]["destination_port"],
        ): flow
        for flow in flows
    }
    if len(planned) != len(flows):
        raise ValueError(
            "El perfil debe distinguir cada flujo por extremos, protocolo y puerto."
        )

    decisions = {}
    with (run_dir / "routing_decisions.jsonl").open() as stream:
        for line in stream:
            row = json.loads(line)
            flow = row["flow"]
            key = tuple(
                flow.get(field)
                for field in (
                    "source_ip",
                    "destination_ip",
                    "ip_protocol",
                    "destination_port",
                )
            )
            if key in planned:
                decision = row["decision"]
                mode = (
                    decision["metadata"].get("routing_mode")
                    if decision["path"]
                    else "rechazado"
                )
                decisions[planned[key]["id"]] = (mode, decision)

    inferred = 0
    if algorithm == "spd":
        profile = config["network"]["links"]
        links = {}
        for link in config["topology"]["links"]:
            if link["id"] in profile:
                a, b = link["source"], link["destination"]
                links[a, b] = links[b, a] = profile[link["id"]]
        usage = Counter()
        qos_by_id = {flow["id"]: flow["qos"] for flow in flows}
        for flow_id, (mode, decision) in decisions.items():
            if not decision["path"]:
                continue
            edges = list(zip(decision["path"], decision["path"][1:]))
            conditions = [links[edge] for edge in edges]
            qos = qos_by_id[flow_id]
            loss_cost = sum(
                math.log1p(-link["loss_percent"] / 100)
                if link["loss_percent"] < 100
                else -math.inf
                for link in conditions
            )
            loss = -100 * math.expm1(loss_cost)
            for edge in edges:
                usage[edge] += qos["min_bandwidth_mbps"]
            compliant = (
                decision["cost"] <= qos["max_delay_ms"]
                and loss <= qos["max_loss_percent"]
                and all(usage[edge] <= links[edge]["bandwidth_mbps"] for edge in edges)
            )
            decisions[flow_id] = ("qos" if compliant else "best_effort", decision)

        received = metadata.get("traffic_metrics", {}).get("flows", {})
        for flow_id in qos_by_id.keys() - decisions.keys():
            if received.get(flow_id, {}).get("packets_received") == 0:
                decisions[flow_id] = ("rechazado", None)
                inferred += 1

    counts = Counter(mode for mode, _ in decisions.values())
    missing = len(flows) - counts["qos"] - counts["best_effort"] - counts["rechazado"]
    percentage = 100 * (counts["best_effort"] + counts["rechazado"]) / len(flows)
    summary = {
        "flujos_solicitados": len(flows),
        "factibles_segun_" + algorithm: counts["qos"],
        "best_effort": counts["best_effort"],
        "rechazados": counts["rechazado"],
        "sin_decision_clasificable": missing,
        "qos_incumplida_pct": percentage if missing == 0 else None,
        "paper_figura_9_pct_aproximado": paper_percent,
        "diferencia_puntos_porcentuales": round(percentage - paper_percent, 3)
        if missing == 0
        else None,
    }
    if algorithm == "spd":
        summary["rechazados_inferidos_sin_ruta_ni_recepcion"] = inferred
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    try:
        summary = summarize(args.run_dir)
    except (OSError, ValueError) as exc:
        parser.exit(1, "{}\n".format(exc))
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
