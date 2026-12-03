"""Compare a completed 500-flow Goodnet SWAY run with Figure 9."""

import argparse
from collections import Counter
import json
from pathlib import Path

import yaml


# Approximate reading of the green SWAY bar in the 500-flow Goodnet group.
PAPER_PERCENT = 2.0


def summarize(run_dir):
    metadata = json.loads((run_dir / "metadata.json").read_text())
    config = yaml.safe_load((run_dir / "resolved_config.yaml").read_text())
    flows = config["traffic"]["config"]["flows"]
    if (
        metadata["status"] != "success"
        or metadata["routing_algorithm"] != "sway"
        or config["topology"]["definition"] != "topologies/definitions/goodnet.yaml"
        or len(flows) != 500
    ):
        raise ValueError("Se requiere una corrida exitosa de SWAY con 500 flujos en Goodnet.")

    host_ips = {host["name"]: host["ip"] for host in config["topology"]["hosts"]}
    planned = {
        (
            host_ips[flow["source"]],
            host_ips[flow["destination"]],
            flow["traffic"]["ip_protocol"],
            flow["traffic"]["destination_port"],
        ): flow["id"]
        for flow in flows
    }
    if len(planned) != len(flows):
        raise ValueError("El perfil debe distinguir cada flujo por extremos, protocolo y puerto.")

    decisions = {}
    with (run_dir / "routing_decisions.jsonl").open() as stream:
        for line in stream:
            row = json.loads(line)
            flow = row["flow"]
            key = tuple(flow.get(field) for field in (
                "source_ip", "destination_ip", "ip_protocol", "destination_port",
            ))
            if key in planned:
                decision = row["decision"]
                mode = decision["metadata"].get("routing_mode") if decision["path"] else "rechazado"
                decisions[planned[key]] = mode

    counts = Counter(decisions.values())
    missing = len(flows) - counts["qos"] - counts["best_effort"] - counts["rechazado"]
    percentage = 100 * (counts["best_effort"] + counts["rechazado"]) / len(flows)
    return {
        "flujos_solicitados": len(flows),
        "factibles_segun_sway": counts["qos"],
        "best_effort": counts["best_effort"],
        "rechazados": counts["rechazado"],
        "sin_decision_clasificable": missing,
        "qos_incumplida_pct": percentage if missing == 0 else None,
        "paper_figura_9_pct_aproximado": PAPER_PERCENT,
        "diferencia_puntos_porcentuales": round(percentage - PAPER_PERCENT, 3)
        if missing == 0 else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(args.run_dir), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
