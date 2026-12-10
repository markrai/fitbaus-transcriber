import argparse
import json
from pathlib import Path


FIELDS = ("subprocess_s", "worker_s", "model_hash_s", "model_load_s", "generation_s",
          "wav_encode_s", "renderer_other_s", "checkpoint_and_validation_s")


def main():
    parser = argparse.ArgumentParser(description="Read private MLX batch timing reports without loading any audio or model.")
    parser.add_argument("workspace", type=Path, help="Narrator workspace containing inputs/")
    parser.add_argument("--job", help="Optional exact job identity; default lists all measured jobs")
    args = parser.parse_args()
    groups = {}
    for path in args.workspace.glob("inputs/*/mlx-performance-*.json"):
        with path.open(encoding="utf-8") as stream:
            row = json.load(stream)
        if row.get("schema") != "fitbaus.mlx-performance/v1":
            continue
        if args.job and row["job_id"] != args.job:
            continue
        groups.setdefault(row["job_id"], []).append(row)
    if not groups:
        print("No MLX performance reports found yet.")
        return
    for job, rows in sorted(groups.items()):
        segments = sum(row["generated_segments"] for row in rows)
        totals = {field: sum(row[field] for row in rows) for field in FIELDS}
        print(f"Job {job} | {len(rows)} batches | {segments} measured segments")
        for field, total in totals.items():
            print(f"  {field:28} {total:10.2f} s")
        print(f"  {'mean subprocess/segment':28} {totals['subprocess_s'] / segments:10.2f} s")
        print(f"  {'mean load/batch':28} {totals['model_load_s'] / len(rows):10.2f} s")
        print("  Generation includes reference conditioning and audio decoding.")
        print("  Reports cover successful invocations only; parent verification/mastering and delivery are excluded.")


if __name__ == "__main__":
    main()
