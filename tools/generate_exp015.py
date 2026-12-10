"""Generate reproducible SWAY Goodnet scenarios from the exp015 template."""

import argparse
from copy import deepcopy
from pathlib import Path
from random import Random

import yaml


ROOT = Path(__file__).resolve().parents[1]
CONFIGS = Path("experiments/configs")
PROFILES = Path("traffic/profiles")
BASE = CONFIGS / "exp015_sway_goodnet_ditg.yaml"
SIZES = (100, 500, 1000, 1500, 2000)
CAPACITIES = (256, 512, 1024, None)
SEED_BASE = 15000


def write_yaml(path, data):
    (ROOT / path).write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def make_profile(count, repetition, hosts):
    seed = SEED_BASE + count * 10 + repetition
    rng = Random(seed)
    ds_count = (count + 5) // 11
    classes = ["ds"] * ds_count + ["ls"] * (count - ds_count)
    rng.shuffle(classes)
    flows = []
    for index, kind in enumerate(classes):
        source, destination = rng.sample(hosts, 2)
        delay = rng.uniform(0.25, 100) if kind == "ds" else rng.uniform(1600, 10000)
        loss_exponent = rng.uniform(-5, -3) if kind == "ds" else rng.uniform(-9, -8)
        duration = rng.randint(1, 34)
        size = rng.randint(94, 699)
        min_rate = max(1, (142 + size * duration - 1) // (size * duration))
        max_rate = min(27716 // (size * duration), 516540 // (8 * size))
        rate = rng.randint(min_rate, max_rate)
        flows.append({
            "id": "flow-{:04d}".format(index + 1),
            "source": source,
            "destination": destination,
            "application": {"class": kind},
            "qos": {
                "max_delay_ms": delay,
                "max_loss_percent": 100 * 10**loss_exponent,
                "min_bandwidth_mbps": rng.uniform(0.0002, 0.0004),
            },
            "traffic": {
                "ip_protocol": 17,
                "destination_port": 10000 + index,
                "packet_size_bytes": size,
                "rate_pps": rate,
                "duration_seconds": duration,
                "start_seconds": index / 200,
                "seed": rng.uniform(0.001, 0.999),
            },
        })
    return {"traffic": {
        "type": "ditg",
        "seed": seed,
        "isolate_receivers": True,
        "flows": flows,
    }}


def generate_scenario(template, count, repetition, capacities):
    suffix = "n{}-rep{:02d}".format(count, repetition)
    profile_path = PROFILES / "ditg_exp015_{}.yaml".format(suffix)
    placement = yaml.safe_load((ROOT / template["topology"]["placement"]).read_text())
    hosts = [host["name"] for host in placement["hosts"]]
    write_yaml(profile_path, make_profile(count, repetition, hosts))

    for capacity in capacities:
        label = "unlimited" if capacity is None else str(capacity)
        experiment_id = "exp015-{}-r{}".format(suffix, label)
        config = deepcopy(template)
        config["experiment"]["id"] = experiment_id
        config["routing"]["parameters"]["rmax"] = capacity
        config["traffic"]["profile"] = str(profile_path)
        path = CONFIGS / "{}_sway_goodnet_ditg.yaml".format(experiment_id)
        write_yaml(path, config)
        print("./scripts/testbed.sh experiment {}".format(experiment_id))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--flows", type=int, choices=SIZES)
    selection.add_argument("--matrix", action="store_true")
    parser.add_argument("--repetition", type=int, choices=range(1, 11), default=1)
    parser.add_argument("--unlimited-only", action="store_true")
    args = parser.parse_args()
    capacities = (None,) if args.unlimited_only else CAPACITIES
    template = yaml.safe_load((ROOT / BASE).read_text())
    if args.matrix:
        for count in SIZES:
            for repetition in range(1, 11):
                generate_scenario(template, count, repetition, capacities)
    else:
        generate_scenario(template, args.flows, args.repetition, capacities)


if __name__ == "__main__":
    main()
