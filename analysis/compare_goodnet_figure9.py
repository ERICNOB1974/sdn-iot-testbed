import argparse
import csv
import sys
from collections import Counter
import json
import math
from pathlib import Path

import yaml

PAPER_PERCENT_BY_ALGORITHM = {
    "sway": {100: 0.0, 500: 2.0, 1000: 2.5, 1500: 2.5, 2000: 22.0},
    "spd": {100: 7.0, 1500: 38.0, 2000: 59.0},
    "larac": {100: 5.0, 500: 1.5, 1000: 2.0, 1500: 23.0, 2000: 60.0},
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
        or algorithm not in PAPER_PERCENT_BY_ALGORITHM
    ):
        raise ValueError("Se requiere GoodNet con SPD, SWAY o LARAC.")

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
    decisions_path = run_dir / "routing_decisions.jsonl"
    if decisions_path.exists():
        rows = decisions_path.read_text().splitlines()
    else:
        rows = []
    for line in rows:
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
    if algorithm in ("spd", "larac"):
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
            delay = (
                sum(link["delay_ms"] for link in conditions)
                if algorithm == "larac"
                else decision["cost"]
            )
            compliant = (
                delay <= qos["max_delay_ms"]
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
    routing = config["routing"]
    limit = routing.get("rule_limit", routing.get("parameters", {}).get("rmax"))
    summary = {
        "experiment_id": config["experiment"]["id"],
        "corrida": run_dir.name,
        "perfil": Path(config["network"]["profile"]).stem,
        "algoritmo": algorithm,
        "reglas_por_switch": limit if limit is not None else "unlimited",
        "timeout_inactividad_s": routing.get("flow_idle_timeout_seconds", 30),
        "flujos_solicitados": len(flows),
        "factibles_segun_" + algorithm: counts["qos"],
        "best_effort": counts["best_effort"],
        "rechazados": counts["rechazado"],
        "sin_decision_clasificable": missing,
        "qos_incumplida_pct": percentage if missing == 0 else None,
        "paper_figura_9_pct_aproximado": paper_percent,
        "diferencia_puntos_porcentuales": round(percentage - paper_percent, 3)
        if missing == 0 and paper_percent is not None
        else None,
    }
    if algorithm in ("spd", "larac"):
        summary["rechazados_inferidos_sin_ruta_ni_recepcion"] = inferred
    return summary


def export_matrix(results):
    manifest = Path(__file__).resolve().parents[1] / "experiments/goodnet_figure9.csv"
    writer = None
    with manifest.open() as source:
        for case in csv.DictReader(source):
            folder = results / case["experiment_id"]
            for run in sorted(folder.glob("run-*")):
                try:
                    row = summarize(run)
                except (OSError, ValueError, KeyError, yaml.YAMLError) as exc:
                    print(f"{run} omitida por {exc}", file=sys.stderr)
                    continue
                row["flujos"] = row.pop("flujos_solicitados")
                if any(str(row[key]) != value for key, value in case.items()) or (
                    row["timeout_inactividad_s"] != 0
                ):
                    print(f"{run} no coincide con la matriz", file=sys.stderr)
                    continue
                row["factibles"] = row.pop("factibles_segun_" + row["algoritmo"])
                row.setdefault("rechazados_inferidos_sin_ruta_ni_recepcion", None)
                if writer is None:
                    writer = csv.DictWriter(sys.stdout, fieldnames=list(row))
                    writer.writeheader()
                writer.writerow(row)
    if writer is None:
        raise ValueError("No hay corridas válidas de la matriz en " + str(results))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument(
        "--csv", action="store_true",
        help="Usar el directorio de resultados y exportar una fila por corrida de la matriz.",
    )
    args = parser.parse_args()
    try:
        if args.csv:
            export_matrix(args.run_dir)
        else:
            print(json.dumps(summarize(args.run_dir), indent=2, ensure_ascii=False))
    except (OSError, ValueError, KeyError, yaml.YAMLError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
