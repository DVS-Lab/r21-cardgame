#!/usr/bin/env python3
"""Package the original group Z images from the four completed VLPFC-seed gPPI fits.

Run on Linux1 from the r21-cardgame checkout:
    python3 code/export_neurovault_cortical_maps.py

To also publish the group archive to the project's GitHub repository:
    python3 code/export_neurovault_cortical_maps.py --publish

The ZIP contains a manifest and the two original FSL directions for each contrast,
with the matching unthresholded and cluster-thresholded images. It is local by
default. No lower-level data are copied and no models are fitted.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from zipfile import BadZipFile, ZipFile, ZipInfo

import reproduce_jneurosci_cortical as repro
from export_right_vs_roi import CONTRASTS, EVIDENCE, verified_group_fits

require = repro.hist.require
SEEDS = {"interactionC4": "left VLPFC", "interactionC5": "right VLPFC"}
DIRECTIONS = {"positive": 1, "negative": 2}
BUNDLE_NAME = "neurovault_cortical_maps.zip"


def map_name(seed, cope, direction, thresholded):
    label = "clusterThresholded" if thresholded else "unthresholded"
    return f"seed-{seed}_cope-{cope}_direction-{direction}_{label}_stat-Z.nii.gz"


def put(archive, name, data):
    # ZipInfo fixes the timestamp so subsequent exports of the same files are identical.
    info = ZipInfo(name)
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    archive.writestr(info, data)


def validate_bundle(payload):
    require(isinstance(payload, bytes), "Expected a completed NeuroVault ZIP")
    expected = {map_name(s, c, d, t) for s in SEEDS for c in CONTRASTS
                for d in DIRECTIONS for t in (False, True)}
    with ZipFile(io.BytesIO(payload)) as archive:
        names = archive.namelist()
        require(len(names) == 17 and set(names) == expected | {"manifest.json"},
                "Unexpected files in the group map archive")
        manifest = json.loads(archive.read("manifest.json"))
        require(manifest["evidence_commit"] == EVIDENCE and manifest["n_participants"] == 28
                and manifest["n_runs"] == 79, "Incorrect provenance or cohort in the group map archive")
        files = manifest["files"]
        require(len(files) == 16 and {row["filename"] for row in files} == expected,
                "Missing or unexpected map records")
        for row in files:
            name = row["filename"]
            require(name == map_name(row["seed_id"], row["cope"], row["direction_relative_to_cope"],
                                     row["is_thresholded"])
                    and hashlib.sha256(archive.read(name)).hexdigest() == row["sha256_nii_gz"],
                    f"Map does not agree with its manifest: {name}")


def group_stat(fits, relpath, expected=None):
    """Choose one exact-grid statistic and reject divergent retried fits."""
    maps = {}
    for group, _ in fits:
        path = group / "cope1.feat" / relpath
        digest = repro.pub.map_digest(path, submitted_grid=True)
        require(digest and len(digest) == 64, f"Missing or invalid group statistic: {path}")
        if expected is not None:
            require(digest == expected, f"Thresholded map differs from the published result: {path}")
        maps[digest] = path
    require(len(maps) == 1, f"Conflicting values across matching group fits: {relpath}")
    digest, path = next(iter(maps.items()))
    return path, digest


def add_model(archive, project, model, template, masks):
    seed, cope = model["seed"], model["cope"]
    fits = verified_group_fits(repro, project, model, template, masks)
    records = []
    require(sorted(s["direction"] for s in model["signed_results"]) == sorted(DIRECTIONS),
            f"Incomplete published contrasts for {seed} COPE {cope}")
    for signed in model["signed_results"]:
        direction = signed["direction"]
        index = DIRECTIONS[direction]
        for thresholded in (False, True):
            relpath = f"thresh_zstat{index}.nii.gz" if thresholded else f"stats/zstat{index}.nii.gz"
            source, voxel_sha = group_stat(
                fits, relpath, signed["thresholded_map_sha256"] if thresholded else None
            )
            data = source.read_bytes()
            name = map_name(seed, cope, direction, thresholded)
            put(archive, name, data)
            records.append({
                "filename": name,
                "analysis": "gPPI",
                "seed": SEEDS[seed],
                "seed_id": seed,
                "cope": cope,
                "direction_relative_to_cope": direction,
                "positive_z_represents": CONTRASTS[cope] if index == 1 else f"-({CONTRASTS[cope]})",
                "native_fsl_stat": relpath,
                "map_type": "Z",
                "is_thresholded": thresholded,
                "sha256_nii_gz": hashlib.sha256(data).hexdigest(),
                "sha256_voxels_float32_le": voxel_sha,
                "FSL_version": model["FSL_version"],
                "inference_for_this_direction": {
                    "cluster_forming_Z": 3.1,
                    "cluster_corrected_p_below": 0.05,
                    "surviving_voxels": signed["surviving_voxels"],
                    "clusters": signed["clusters"],
                },
            })
    return records


def export(project, destination):
    hist = repro.hist
    report = json.loads(subprocess.check_output(
        ["git", "-C", str(project), "show", f"{EVIDENCE}:{repro.RESULT}"]))
    cohort = hist.roster(project)
    template = hist.template(project)
    require(repro.expected_roster(template) == sorted(cohort)
            and len(cohort) == report["n_participants"] == 28
            and sum(map(len, cohort.values())) == report["n_runs"] == 79,
            "Cohort differs from the published 28 participants and 79 runs")
    models = report["models"]
    expected = {(seed, cope) for seed in SEEDS for cope in CONTRASTS}
    require(len(models) == 4 and {(m["seed"], m["cope"]) for m in models} == expected,
            "Incomplete seed or contrast coverage")
    for seed in SEEDS:
        hist.check_seed(project, seed)
    masks = repro.vs_positions(project)
    require(set(masks) == {"left", "right"}, "Original VS reference masks could not be verified")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        path = Path(tmp) / BUNDLE_NAME
        records = []
        with ZipFile(path, "w") as archive:
            for model in models:
                print(f"Checking {model['seed']} COPE {model['cope']}", file=sys.stderr, flush=True)
                records.extend(add_model(archive, project, model, template, masks))
            manifest = {
                "evidence_commit": EVIDENCE,
                "analysis": report["analysis"],
                "n_participants": report["n_participants"],
                "n_runs": report["n_runs"],
                "image_space": "MNI152NLin2009cAsym",
                "voxel_size_mm": [3, 3, 3],
                "shape": [65, 77, 65],
                "files": records,
            }
            put(archive, "manifest.json", json.dumps(manifest, indent=2, sort_keys=True, allow_nan=False) + "\n")
        payload = path.read_bytes()
        validate_bundle(payload)
        path.chmod(0o600)
        os.replace(path, destination)
        return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, help="destination ZIP path")
    parser.add_argument("--publish", action="store_true", help="also push the verified group archive to main")
    args = parser.parse_args()
    project = args.project.resolve()
    destination = (args.output or project / repro.SUBDIR / BUNDLE_NAME).resolve()
    payload = export(project, destination)
    print(f"Saved {destination}", flush=True)
    if args.publish:
        repro.git_publish(project, repro.NEUROVAULT_MAPS, payload)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, BadZipFile, repro.hist.Prerequisite, subprocess.CalledProcessError) as error:
        sys.exit(f"NeuroVault group map export stopped: {error}")
