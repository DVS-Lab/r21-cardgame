#!/usr/bin/env python3
"""Print aggregate right-VS results from the four completed cortical group fits.

Run from the r21-cardgame repository with a Python that includes SciPy:
    python3 code/export_right_vs_roi.py --publish

Omit --publish to keep the aggregate local. No FEAT fits are launched.

The outcome is the participant mean of the original, signed fixed-effects
COPE across all 120 right-VS voxels. Each participant contributes once.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
from statistics import mean, stdev
import subprocess
import sys

from scipy.stats import t as student_t

import reproduce_jneurosci_cortical as repro
from export_jneurosci_cortical_figure import get_values

EVIDENCE = "0514dd14bff56e33369a12603225dc99b153ea25"
CONTRASTS = {
    16: "(VLPFC - TPJ in reward) + (VLPFC - TPJ in punishment)",
    19: "(VLPFC - TPJ in reward) - (VLPFC - TPJ in punishment)",
}


def verified_group_fits(repro, project, model, template, masks):
    hist, pub = repro.hist, repro.pub
    seed, cope = model["seed"], model["cope"]
    matches = {}
    groups = project / repro.SUBDIR / "groups"
    pattern = f"{seed}-cope{cope}-*/attempt-*/{hist.TARGET}/{repro.name_for(seed, cope)}.gfeat"
    for group in sorted(groups.glob(pattern)):
        level = group / "cope1.feat"
        if not all(pub.finished_report(p / "report.html") for p in (group, level)):
            continue
        checked = repro.group_summary(group, seed, cope, template, "reproduced", masks)
        if checked["signed_results"] != model["signed_results"]:
            continue
        paths = [Path(p) for _, p in pub._inputs(hist.fsf(group / "design.fsf"))]
        # Verify that FEAT's frozen participant inputs still have the content
        # used to name this group at run time, including when both signs are null.
        records = repro.frozen_sources(paths, seed, cope, template)
        checksums = [[person, entry[1]] for person, entry in records.items()]
        signature = hashlib.sha256(json.dumps(
            [hist.TEMPLATE_SHA, seed, cope, model["FSL_version"], checksums]
        ).encode()).hexdigest()
        hist.require(group.parents[2].name == f"{seed}-cope{cope}-{signature[:16]}",
                     f"Frozen inputs changed for {seed} COPE {cope}")
        matches.setdefault(signature, []).append((group, paths))
    hist.require(len(matches) == 1,
                 f"Expected one verified input set for {seed} COPE {cope}, found {len(matches)}")
    return next(iter(matches.values()))


def get_frozen_paths(repro, project, model, template, masks):
    return verified_group_fits(repro, project, model, template, masks)[-1][1]


def summarize(values):
    n = len(values)
    center = mean(values)
    se = stdev(values) / math.sqrt(n)
    if se <= 0 or not math.isfinite(se):
        raise ValueError("ROI contrasts have no finite between-participant standard error")
    df = n - 1
    statistic = center / se
    width = float(student_t.ppf(0.975, df)) * se
    return {"mean_cope": center, "ci95_unadjusted": [center - width, center + width],
            "t": statistic, "df": df, "p_two_sided": float(2 * student_t.sf(abs(statistic), df))}


def adjust_holm(results):
    lower_bound = 0.0
    for rank, row in enumerate(sorted(results, key=lambda r: r["p_two_sided"])):
        lower_bound = max(lower_bound, min(1.0, (len(results) - rank) * row["p_two_sided"]))
        row["p_holm"] = lower_bound


def extract(project):
    hist = repro.hist
    template = hist.template(project)
    cohort = hist.roster(project)
    masks = repro.vs_positions(project)
    positions = masks.get("right", [])
    report = json.loads(subprocess.check_output(
        ["git", "-C", str(project), "show", f"{EVIDENCE}:{repro.RESULT}"]))
    hist.require(len(positions) == 120, "Missing or unverified original 120-voxel right VS")
    hist.require(repro.expected_roster(template) == sorted(cohort)
                 and len(cohort) == report["n_participants"] == 28
                 and sum(map(len, cohort.values())) == report["n_runs"] == 79, "Cohort mismatch")
    models = report["models"]
    expected = {(seed, cope) for seed in ("interactionC4", "interactionC5") for cope in CONTRASTS}
    hist.require(len(models) == 4 and {(m["seed"], m["cope"]) for m in models} == expected,
                 "Incomplete or duplicate published group results")
    for seed in ("interactionC4", "interactionC5"):
        hist.check_seed(project, seed)
    results = []
    for model in models:
        seed, cope = model["seed"], model["cope"]
        estimates = []
        for path in get_frozen_paths(repro, project, model, template, masks):
            mask = get_values(path.parent.parent / "mask.nii.gz", positions)
            variances = get_values(path.with_name("varcope1.nii.gz"), positions)
            n_valid = sum(m > 0 and v > 0 for m, v in zip(mask, variances))
            hist.require(n_valid == 120, f"{seed} COPE {cope}: an L2 map covers {n_valid}/120 right-VS voxels")
            estimates.append(mean(get_values(path, positions)))
        hist.require(len(estimates) == 28, "Incomplete participant contrasts")
        results.append({"seed": seed, "cope": cope, "contrast_weights": CONTRASTS[cope], **summarize(estimates)})
    adjust_holm(results)
    return {"evidence_commit": EVIDENCE, "roi": "right VS, reward > punishment block activation",
            "roi_sha256_uncompressed_membership": repro.VS["right"], "roi_voxels": 120,
            "n_participants": 28, "n_runs": 79, "p_adjustment": "Holm across all four two-sided tests",
            "estimator": "Unweighted mean of 28 participant means of signed fixed-effects COPEs",
            "results": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--publish", action="store_true", help="push only the four aggregate ROI results to main")
    args = parser.parse_args()
    project = args.project.resolve()
    result = extract(project)
    path = project / repro.SUBDIR / Path(repro.RIGHT_VS_ROI).name
    repro.write_json(path, result)
    print(json.dumps(result, indent=2, allow_nan=False), flush=True)
    print(f"Saved {path}", file=sys.stderr, flush=True)
    if args.publish:
        repro.git_publish(project, repro.RIGHT_VS_ROI, result)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, repro.hist.Prerequisite, subprocess.CalledProcessError) as error:
        sys.exit(f"Right VS ROI export stopped: {error}")
