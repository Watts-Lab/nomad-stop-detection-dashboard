"""Build isolated pilot caches with an editable NOMAD checkout of PR #457.

Run python build_cache/generate_garden_city.py --users 3 from the dashboard repo.
Use --dashboard to rebuild the three public Garden City demos and metrics.
Without that flag, experiments stay in build_cache. Times include travel.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
from time import perf_counter

import pandas as pd

import nomad.data as data
from nomad.city_gen import City
from nomad.map_utils import blocks_to_mercator_gdf
from generate_algorithm_cache import CONFIG_DIR, DEFAULT_ALGORITHMS, REPO_ROOT, generate_cache
from generate_gt_trajectories import generate_trajectories


HOME, WORK, SHOP = "h-x20-y21", "w-x10-y43", "r-x11-y50"
DIARIES = {
    "original": [("h-x14-y11", 40), ("w-x17-y8", 100), ("h-x14-y11", 40)],
    "commute": [(HOME, 40), (WORK, 100), (HOME, 40)],
    "repeat": [(HOME, 30), (SHOP, 30), (WORK, 60), (SHOP, 30), (HOME, 30)],
    "neighbors": [(HOME, 30), (SHOP, 40), ("r-x16-y55", 40), ("r-x24-y55", 40), (HOME, 30)],
    "pickup": [(HOME, 40), (SHOP, 12), (WORK, 88), (HOME, 40)],
}


def run(name, users, algorithms):
    start = perf_counter()
    key = f"garden_{name}"
    folder = CONFIG_DIR / key
    folder.mkdir(exist_ok=True)
    data_dir = Path(data.__file__).parent
    original = name == "original"
    path = (data_dir / "garden-city.gpkg" if original else
            data_dir.parents[1] / "examples/research/garden-city-revamp.gpkg")
    if not path.is_file():
        raise FileNotFoundError(f"{path} missing. Install the PR #457 checkout with pip install -e .")
    city = City.from_geopackage(path)
    buildings = blocks_to_mercator_gdf(
        city.buildings_gdf[["id", "building_type", "geometry"]],
        block_size=city.block_side_length, false_easting=city.web_mercator_origin_x,
        false_northing=city.web_mercator_origin_y, rotation_deg=city.rotation_deg,
    )
    buildings.to_parquet(folder / "buildings.parquet", index=False)
    diary = pd.DataFrame(DIARIES[name], columns=["location", "duration"])
    elapsed = diary.duration.cumsum() - diary.duration
    diary["datetime"] = pd.Timestamp("2024-06-01 08:00-04:00") + pd.to_timedelta(elapsed, unit="min")
    diary["timestamp"] = diary.datetime.map(lambda t: int(t.timestamp()))
    diary.to_csv(folder / "destinations.csv", index=False)
    config = {
        "dt": 0.2, "N": users, "name_count": 2, "name_seed": 2025,
        "city_file": str(path), "buildings_file": str(folder / "buildings.parquet"),
        "destination_diary_file": str(folder / "destinations.csv"),
        "output_files": {f"{k}_path": str(folder / k) for k in ["sparse", "diaries", "homes"]},
        "agent_params": {
            "agent_homes": diary.location.iloc[0],
            "agent_workplaces": "w-x17-y8" if original else WORK,
            "seed_trajectory": list(range(users)), "seed_sparsity": list(range(users)),
            "beta_ping": 4, "beta_durations": None, "beta_start": None,
            "ha": 15 / city.block_side_length,
            # Slow walking at 0.82 m/s (PMID 33030707). Pauses are exploratory.
            "street_speed": 3.33 if original else 0.82 * 60 / city.block_side_length,
            "street_still_prob": 0 if original else 0.1,
        },
    }
    (CONFIG_DIR / f"config_{key}.json").write_text(json.dumps(config, indent=2))
    generate_trajectories([key], users)
    cache = folder / "cache"
    generate_cache(key, cache, algorithms, max_users=users, workers=1)
    visits = pd.read_parquet(cache / "diary").dropna(subset=["location"]).sort_values("timestamp")
    observed = visits.groupby("user_id").location.apply(list)
    if len(observed) != users or any(seq != diary.location.tolist() for seq in observed):
        raise ValueError(f"Visit order or count mismatch in {key}: {observed}")
    visits.to_csv(folder / "visits.csv", index=False)
    size = sum(f.stat().st_size for f in cache.rglob("*") if f.is_file())
    print(f"{key}: {users} users, {size:,} bytes, {perf_counter()-start:.2f} s", flush=True)
    return cache


def refresh_dashboard():
    dashboard = REPO_ROOT / "dashboard"
    public = dashboard / "public"
    for name in ("repeat", "neighbors", "pickup"):
        cache = run(name, 3, DEFAULT_ALGORITHMS)
        directory = f"garden-{name}"
        subprocess.run([
            sys.executable, str(dashboard / "scripts/generate_aggregated_metrics_json.py"),
            "--cache-dir", str(cache),
            "--output-dir", str(public / "echarts-prototype" / directory),
        ], check=True)
        shutil.copytree(cache, public / "cached-results/stop-detection-cache" / directory,
                        dirs_exist_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dashboard", action="store_true",
                        help="Refresh all three public Garden City scenarios with three agents and all demo algorithms.")
    parser.add_argument("--users", type=int, default=3)
    parser.add_argument("--scenarios", nargs="+", choices=DIARIES, default=list(DIARIES))
    parser.add_argument("--algorithms", nargs="+", choices=DEFAULT_ALGORITHMS, default=["sequential_first"])
    args = parser.parse_args()
    if args.dashboard:
        if len(sys.argv) != 2:
            parser.error("Use --dashboard alone. Custom runs are local experiments.")
        refresh_dashboard()
        sys.exit(0)
    if args.users < 1:
        parser.error("--users must be positive")
    for scenario in args.scenarios:
        run(scenario, args.users, args.algorithms)
