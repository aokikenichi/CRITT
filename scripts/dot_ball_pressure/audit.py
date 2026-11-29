"""Independently reconstruct outcomes from raw JSON and resample entire matches."""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
PHASES = ("powerplay", "middle", "death")
BUCKETS = ("0", "1", "2", "3", "4", "5+")


def audit(zip_path, release):
    metadata = release["metadata"]
    digest = sha256(zip_path.read_bytes()).hexdigest()
    if digest != metadata["sha256"]:
        raise ValueError(f"ZIP SHA-256 {digest} differs from release {metadata['sha256']}")
    totals = defaultdict(Counter)
    per_match = []
    japan = metadata["countries"]["Japan"]
    with ZipFile(zip_path) as archive:
        for name in sorted(archive.namelist()):
            if not name.endswith(".json"):
                continue
            raw = json.loads(archive.read(name))
            day = min(raw["info"]["dates"])
            matched = japan["from"] <= day <= japan["to"]
            row = np.zeros((4, 4), dtype=int)  # n, wicket, dot, positive team runs
            for inn in raw.get("innings", []):
                if inn.get("super_over"):
                    continue
                team = inn["team"]
                balls = [(over["over"], b) for over in inn.get("overs", []) for b in over["deliveries"]]
                continuation = []
                for j, (over, b) in enumerate(balls):
                    dots = 0
                    for prior in reversed(continuation[-5:]):
                        if not prior:
                            break
                        dots += 1
                    phase = PHASES[0 if over < 6 else 1 if over < 15 else 2]
                    total = b["runs"]["total"]
                    dot = total == 0 and not {"wides", "noballs"}.intersection(b.get("extras", {}))
                    wickets = b.get("wickets", [])
                    out = any(w["kind"] not in ("retired hurt", "retired not out") for w in wickets)
                    cont = bool(dot and not wickets)
                    continuation.append(cont)
                    window = [b] if not cont else [x for _, x in balls[j:j+2]]
                    scoring = next((x for x in window if x["runs"]["total"]), None)
                    c = Counter(n=1, dot=int(dot), score=int(total > 0), wicket=int(out),
                                boundary=int(b["runs"]["batter"] in (4, 6) and not b["runs"].get("non_boundary")),
                                escape=int(scoring is not None), escapeN=int(not cont or len(window) == 2),
                                batter=int(scoring is not None and scoring["runs"]["batter"] > 0),
                                both=int(total > 0 and out))
                    c["run" + str(min(total, 7))] = 1
                    groups = ["world", "team:" + team]
                    if team != "Japan":
                        groups.append("world-ex-japan")
                    if matched:
                        groups += [g + "-jp-period" for g in groups if g.startswith("world")]
                    for group in groups:
                        totals[group, phase, BUCKETS[dots]].update(c)
                    vector = (1, int(out), int(dot), int(total > 0))
                    if dots in (0, 5):
                        row[int(dots == 5)] += vector
                    if matched and dots:
                        row[2 if team == "Japan" else 3] += vector
            if row[0, 0]:
                per_match.append(row)
    checks = 0
    for group, phases in release["groups"].items():
        for phase in PHASES:
            for bucket in BUCKETS:
                c = totals[group, phase, bucket]
                cell = phases[phase][bucket]
                observed = {"n": cell["n"], "escapeN": cell["escapeN"], "both": cell["scoreAndWicket"]}
                observed.update({k: v[0] for k, v in cell["metrics"].items()})
                observed.update({"run" + k.rstrip("+"): v[0] for k, v in cell["runs"].items()})
                for k, value in observed.items():
                    if c[k] != value:
                        raise ValueError((group, phase, bucket, k, c[k], value))
                checks += 1
    rows = np.asarray(per_match)
    rng = np.random.default_rng(20261129)
    boot = []
    for _ in range(3000):
        sample = rows[rng.integers(len(rows), size=len(rows))].sum(axis=0)
        rates = sample[:, 1:] / sample[:, :1]
        boot.append([rates[1, 0], rates[1, 0]-rates[0, 0], rates[1, 1]-rates[0, 1],
                     rates[2, 2]-rates[3, 2]])
    intervals = np.quantile(boot, [.025, .975], axis=0).T.tolist()
    source = {}
    for bucket in ("0", "5+"):
        c = sum((totals["world", phase, bucket] for phase in PHASES), Counter())
        source[bucket] = {k: c[k] for k in ("escape", "batter", "escapeN")}
    # Direct standardization to Japan's mix of phases among deliveries after a dot.
    weight_sum = weighted = 0
    for phase in PHASES:
        jp = sum((totals["team:Japan", phase, key] for key in BUCKETS[1:]), Counter())
        ref = sum((totals["world-ex-japan-jp-period", phase, key] for key in BUCKETS[1:]), Counter())
        weighted += jp["n"] * ref["score"] / ref["n"]
        weight_sum += jp["n"]
    print(json.dumps(dict(sha256=digest, cells=checks, matches=len(rows), phaseStandardizedRestScore=weighted/weight_sum,
                          bootstrap=dict(zip(("wicket5", "wicketGap", "dotGap", "japanScoreGap"), intervals)),
                          firstScoringDelivery=source), indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--release", type=Path, default=ROOT / "data/dot-ball-pressure.json")
    args = parser.parse_args()
    audit(args.archive, json.loads(args.release.read_text()))
