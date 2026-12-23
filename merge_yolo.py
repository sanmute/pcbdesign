"""Merge several YOLO-format datasets into one with a unified class list.

Each source dataset is a folder with data.yaml and train/valid/test splits, each holding images/ and labels/.
A mapping JSON says which source class names become which unified class. Unmapped classes are dropped.
Exact duplicate images (same bytes) are kept once. The pooled data is re-split with a fixed seed.
"""

import hashlib
import json
import random
import shutil
from collections import Counter
from pathlib import Path

import yaml

SPLITS = ("train", "valid", "test")
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def read_source_names(dataset_dir):
    with open(Path(dataset_dir) / "data.yaml", encoding="utf-8") as f:
        names = yaml.safe_load(f)["names"]
    if isinstance(names, dict):
        return [names[k] for k in sorted(names, key=int)]
    return list(names)


def iter_pairs(dataset_dir):
    dataset_dir = Path(dataset_dir)
    for split in SPLITS:
        image_dir = dataset_dir / split / "images"
        label_dir = dataset_dir / split / "labels"
        if not image_dir.is_dir():
            continue
        for image_path in sorted(image_dir.iterdir()):
            if image_path.suffix.lower() not in IMAGE_SUFFIXES:
                continue
            label_path = label_dir / (image_path.stem + ".txt")
            yield image_path, label_path


def remap_label_lines(label_path, source_names, class_map):
    kept, dropped = [], 0
    if not label_path.exists():
        return kept, dropped
    for line in label_path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        source_id = int(parts[0])
        if source_id >= len(source_names):
            dropped += 1
            continue
        unified = class_map.get(source_names[source_id])
        if unified is None:
            dropped += 1
            continue
        kept.append(" ".join([str(unified)] + parts[1:5]))
    return kept, dropped


def file_digest(path):
    return hashlib.md5(path.read_bytes()).hexdigest()


def merge_datasets(sources, mapping, out_dir, val_fraction=0.15, seed=0):
    """sources: dict name -> dataset folder. mapping: dict name -> {source_class: unified_class}.
    Returns the unified class list and a stats dict."""
    unified_names = []
    for name in mapping:
        for unified in mapping[name].values():
            if unified not in unified_names:
                unified_names.append(unified)
    unified_names = sorted(unified_names)
    unified_id = {n: i for i, n in enumerate(unified_names)}

    out_dir = Path(out_dir)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    items = []
    seen_digests = set()
    stats = {"sources": {}, "duplicates_skipped": 0, "images_written": 0, "class_boxes": Counter()}

    for name, folder in sources.items():
        if name not in mapping:
            raise KeyError(f"no class mapping for source '{name}'")
        source_names = read_source_names(folder)
        class_map = {src: unified_id[unified] for src, unified in mapping[name].items()}
        source_stats = {"images": 0, "boxes_kept": 0, "boxes_dropped": 0, "empty_images": 0}
        for image_path, label_path in iter_pairs(folder):
            lines, dropped = remap_label_lines(label_path, source_names, class_map)
            source_stats["boxes_dropped"] += dropped
            source_stats["images"] += 1
            if not lines:
                source_stats["empty_images"] += 1
                continue
            digest = file_digest(image_path)
            if digest in seen_digests:
                stats["duplicates_skipped"] += 1
                continue
            seen_digests.add(digest)
            source_stats["boxes_kept"] += len(lines)
            for line in lines:
                stats["class_boxes"][unified_names[int(line.split()[0])]] += 1
            items.append((f"{name}__{image_path.stem}", image_path, lines))
        stats["sources"][name] = source_stats

    rng = random.Random(seed)
    rng.shuffle(items)
    n_val = max(1, int(len(items) * val_fraction)) if items else 0
    splits = {"val": items[:n_val], "train": items[n_val:]}

    for split, split_items in splits.items():
        (out_dir / split / "images").mkdir(parents=True, exist_ok=True)
        (out_dir / split / "labels").mkdir(parents=True, exist_ok=True)
        for stem, image_path, lines in split_items:
            shutil.copy2(image_path, out_dir / split / "images" / (stem + image_path.suffix.lower()))
            (out_dir / split / "labels" / (stem + ".txt")).write_text("\n".join(lines) + "\n", encoding="utf-8")
            stats["images_written"] += 1

    data_yaml = {
        "path": str(out_dir.resolve()),
        "train": "train/images",
        "val": "val/images",
        "names": {i: n for i, n in enumerate(unified_names)},
    }
    with open(out_dir / "data.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(data_yaml, f, sort_keys=False)
    with open(out_dir / "merge_stats.json", "w", encoding="utf-8") as f:
        json.dump(
            {**stats, "class_boxes": dict(stats["class_boxes"]), "unified_names": unified_names, "seed": seed,
             "val_fraction": val_fraction, "train_images": len(splits["train"]), "val_images": len(splits["val"])},
            f, indent=2,
        )
    return unified_names, stats


def load_mapping(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)
