"""Benchmark deterministic, Donut, and optional Ollama LLM extractors on real CORD receipts."""

from __future__ import annotations

import argparse
import json
import os
import platform
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter
from typing import Any

import cv2
import psutil

from backend.extractors.deterministic import DeterministicExtractor
from backend.extractors.donut_extractor import DonutExtractor
from backend.extractors.llm_extractor import LlmExtractor
from evaluation.blind_scoring import (
    BLIND_SPLIT,
    check_matching_pair,
    encode_json,
    load_blind_manifest,
    load_merge_base,
    publish_files,
    read_ocr_cache,
    refuse,
    require_full_scoring,
    resolve_cache_dir,
    resolve_destinations,
    sha256_hex,
)
from evaluation.ocr_benchmark import item_f1

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST = ROOT / ".local" / "datasets" / "cord-v2" / "manifest.json"
DEFAULT_CACHE = ROOT / ".local" / "datasets" / "cord-v2" / "ocr_cache"
DEFAULT_OUTPUT = ROOT / "evaluation" / "extractor_comparison.json"
DEFAULT_ROWS = ROOT / ".local" / "extractor_rows.json"
DEFAULT_BLIND_OUTPUT = ROOT / "evaluation" / "extractor_blind_comparison.json"
DEFAULT_BLIND_ROWS = ROOT / ".local" / "extractor_blind_rows.json"


def score_extractor(
    extractor: Any,
    fixtures: list[dict[str, Any]],
    dataset_root: Path,
    ocr_cache: dict[str, dict[str, Any]] | None,
    *,
    ocr_label: str,
    mode: str,
    needs_image: bool,
    limit: int | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if hasattr(extractor, "warmup"):
        extractor.warmup()
    proc = psutil.Process(os.getpid())
    subset = fixtures[:limit] if limit else fixtures
    rows: list[dict[str, Any]] = []

    for fixture in subset:
        fid = fixture["id"]
        cached = (ocr_cache or {}).get(fid, {})
        tokens = cached.get("tokens", [])
        ocr_latency = float(cached.get("latencyMs", 0.0))

        image = None
        if needs_image:
            image = cv2.imread(str(dataset_root / fixture["path"]))
            if image is not None and max(image.shape[:2]) > 1500:
                s = 1500.0 / max(image.shape[:2])
                image = cv2.resize(image, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)

        t0 = perf_counter()
        failure = None
        cached_donut = getattr(extractor, "_eval_image_cache", None)
        if isinstance(cached_donut, dict) and fid in cached_donut:
            raw_prop, ext_ms, failure = cached_donut[fid]
            if failure is not None:
                prop = raw_prop
            else:
                from backend.extractors.base import reconcile_provenance

                prop = reconcile_provenance(
                    raw_prop["values"],
                    tokens,
                    fixture["locale"],
                    meta=raw_prop.get("extractor"),
                )
        else:
            try:
                prop = extractor.extract(tokens, fixture["locale"], image=image)
            except Exception as exc:  # noqa: BLE001
                prop = {
                    "values": {
                        "merchant": None,
                        "date": None,
                        "tax": None,
                        "discount": None,
                        "total": None,
                        "items": [],
                    },
                    "sources": {},
                    "warnings": ["extractor_failed"],
                    "differenceMinor": None,
                    "extractor": {"name": getattr(extractor, "name", "unknown"), "latencyMs": 0.0},
                }
                failure = str(exc)
            ext_ms = round((perf_counter() - t0) * 1000, 1)
            if isinstance(cached_donut, dict):
                cached_donut[fid] = (prop, ext_ms, failure)

        pred = prop["values"]
        truth = fixture["fields"]
        prec, rec, f1 = item_f1(truth["items"], pred["items"])
        ext_meta = prop.get("extractor") or {}
        rows.append(
            {
                "id": fid,
                "prepMs": float(cached.get("prepMs", 0.0)),
                "ocrMs": float(cached.get("ocrMs", ocr_latency)),
                "ocrLatencyMs": ocr_latency,
                "extractorLatencyMs": ext_ms,
                "totalLatencyMs": round(ocr_latency + ext_ms, 1),
                "merchantExact": truth.get("merchant") == pred.get("merchant")
                if truth.get("merchant") is not None
                else None,
                "dateExact": truth.get("date") == pred.get("date") if truth.get("date") is not None else None,
                "totalExact": truth["total"] == pred["total"] if truth["total"] is not None else None,
                "taxExact": truth["tax"] == pred["tax"] if truth["tax"] is not None else None,
                "discountExact": truth["discount"] == pred["discount"] if truth["discount"] is not None else None,
                "itemPrecision": prec,
                "itemRecall": rec,
                "itemF1": f1,
                "discrepancy": bool(prop.get("differenceMinor")),
                "unsupported": "unsupported_fields" in prop.get("warnings", []),
                "promptTokens": ext_meta.get("promptTokens"),
                "completionTokens": ext_meta.get("completionTokens"),
                "predictedTotal": pred["total"],
                "truthTotal": truth["total"],
                "predictedItems": len(pred["items"]),
                "truthItems": len(truth["items"]),
                "failure": failure,
            }
        )

    mem = proc.memory_info()
    peak_mib = round(getattr(mem, "peak_wset", mem.rss) / (1024 * 1024), 1)
    matched_ocr = [ocr_cache[f["id"]] for f in subset if ocr_cache and f["id"] in ocr_cache]
    scoped_ocr = [c for c in matched_ocr if c.get("charEdits") is not None and c.get("chars")]
    full_ocr = [c for c in matched_ocr if c.get("fullPageCharEdits") is not None and c.get("chars")]
    region_cer = (
        round(sum(c["charEdits"] for c in scoped_ocr) / max(1, sum(c["chars"] for c in scoped_ocr)), 4)
        if scoped_ocr
        else None
    )
    region_wer = (
        round(sum(c["wordEdits"] for c in scoped_ocr) / max(1, sum(c["words"] for c in scoped_ocr)), 4)
        if scoped_ocr
        else None
    )
    full_cer = (
        round(sum(c["fullPageCharEdits"] for c in full_ocr) / max(1, sum(c["chars"] for c in full_ocr)), 4)
        if full_ocr
        else None
    )
    full_wer = (
        round(sum(c["fullPageWordEdits"] for c in full_ocr) / max(1, sum(c["words"] for c in full_ocr)), 4)
        if full_ocr
        else None
    )
    ocr_times = [r["ocrLatencyMs"] for r in rows]
    ext_times = [r["extractorLatencyMs"] for r in rows]
    tot_times = [r["totalLatencyMs"] for r in rows]
    merchant_hits = [r["merchantExact"] for r in rows if r["merchantExact"] is not None]
    date_hits = [r["dateExact"] for r in rows if r["dateExact"] is not None]
    total_hits = [r["totalExact"] for r in rows if r["totalExact"] is not None]
    tax_hits = [r["taxExact"] for r in rows if r["taxExact"] is not None]
    disc_hits = [r["discountExact"] for r in rows if r["discountExact"] is not None]

    prompt_toks = [r["promptTokens"] for r in rows if r["promptTokens"] is not None]
    comp_toks = [r["completionTokens"] for r in rows if r["completionTokens"] is not None]

    summary = {
        "ocr": ocr_label,
        "mode": mode,
        "extractor": extractor.name,
        "extractorVersion": extractor.version,
        "inDomainTrained": extractor.name == "donut",
        "receipts": len(rows),
        "failures": sum(1 for r in rows if r["failure"]),
        "cer": region_cer if region_cer is not None else full_cer,
        "wer": region_wer if region_wer is not None else full_wer,
        "regionScopedCer": region_cer,
        "regionScopedWer": region_wer,
        "fullPageCer": full_cer,
        "fullPageWer": full_wer,
        "merchantAccuracy": round(sum(1 for x in merchant_hits if x) / len(merchant_hits), 4)
        if merchant_hits
        else None,
        "merchantDenominator": len(merchant_hits),
        "dateAccuracy": round(sum(1 for x in date_hits if x) / len(date_hits), 4) if date_hits else None,
        "dateDenominator": len(date_hits),
        "totalAccuracy": round(sum(1 for x in total_hits if x) / len(total_hits), 4) if total_hits else None,
        "totalCorrect": sum(1 for x in total_hits if x),
        "totalDenominator": len(total_hits),
        "taxExact": round(sum(1 for x in tax_hits if x) / len(tax_hits), 4) if tax_hits else None,
        "taxCorrect": sum(1 for x in tax_hits if x),
        "taxDenominator": len(tax_hits),
        "discountExact": round(sum(1 for x in disc_hits if x) / len(disc_hits), 4) if disc_hits else None,
        "discountCorrect": sum(1 for x in disc_hits if x),
        "discountDenominator": len(disc_hits),
        "itemPrecision": round(sum(r["itemPrecision"] for r in rows) / len(rows), 4),
        "itemRecall": round(sum(r["itemRecall"] for r in rows) / len(rows), 4),
        "itemF1": round(sum(r["itemF1"] for r in rows) / len(rows), 4),
        "itemsDenominator": len(rows),
        "discrepancyShare": round(sum(1 for r in rows if r["discrepancy"]) / len(rows), 4),
        "unsupportedShare": round(sum(1 for r in rows if r["unsupported"]) / len(rows), 4),
        "ocrP50Ms": round(median(ocr_times), 1) if matched_ocr else None,
        "ocrP95Ms": (
            round(quantiles(ocr_times, n=20, method="inclusive")[18], 1) if len(ocr_times) > 1 else ocr_times[0]
        )
        if matched_ocr
        else None,
        "extractorP50Ms": round(median(ext_times), 1),
        "extractorP95Ms": round(quantiles(ext_times, n=20, method="inclusive")[18], 1)
        if len(ext_times) > 1
        else ext_times[0],
        "e2eP50Ms": round(median(tot_times), 1),
        "e2eP95Ms": round(quantiles(tot_times, n=20, method="inclusive")[18], 1)
        if len(tot_times) > 1
        else tot_times[0],
        "peakMiB": peak_mib,
        "meanPromptTokens": round(sum(prompt_toks) / len(prompt_toks), 1) if prompt_toks else None,
        "meanCompletionTokens": round(sum(comp_toks) / len(comp_toks), 1) if comp_toks else None,
    }
    return summary, rows


def _split_spec(spec: str) -> tuple[str, str]:
    ocr_name, _, mode = spec.rpartition("_")
    if not ocr_name or mode not in ("raw", "corrected"):
        refuse(f"--ocr-specs entry {spec!r} must look like <engine>_raw or <engine>_corrected")
    return ocr_name, mode


def _load_caches(
    specs: list[str], cache_dir: Path, split: str, manifest_sha: str, fixtures: list[dict[str, Any]]
) -> dict[str, dict[str, dict[str, Any]]]:
    """Every requested OCR cache, checked before any extractor runs; a missing or stale one refuses the run."""
    for spec in specs:
        _split_spec(spec)
    return {
        spec: read_ocr_cache(
            cache_dir / f"{spec}.json", spec=spec, split=split, manifest_sha256=manifest_sha, fixtures=fixtures
        )
        for spec in specs
    }


def _merge_base(
    merge: bool, output: Path, rows_output: Path, *, split: str, manifest_sha: str, receipts: int
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """The earlier summaries and rows a ``--merge`` run extends; refuse if they are not one matching pair."""
    if not (merge and output.is_file()):
        return [], {}
    base = load_merge_base(output, split=split, manifest_sha256=manifest_sha, receipts=receipts)
    check_matching_pair(base, output, rows_output)
    rows: dict[str, list[dict[str, Any]]] = {}
    if rows_output.is_file():
        try:
            rows = dict(json.loads(rows_output.read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            refuse(f"cannot merge into {rows_output}: {exc}")
    return list(base["results"]), rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="OCR results written by evaluation.ocr_benchmark; blind_test defaults to the shared blind cache, "
        "other splits to the CORD cache",
    )
    parser.add_argument("--split", choices=("validation", "test", "blind_test"), default="test")
    parser.add_argument("--ocr-specs", nargs="+", default=["doctr-fast_raw", "doctr-fast_corrected"])
    parser.add_argument("--extractors", nargs="+", default=["deterministic", "donut"])
    parser.add_argument("--ollama-model", default="gemma4:latest")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--merge", action="store_true", help="extend an earlier report scored from the same manifest")
    parser.add_argument("--output", type=Path, default=None, help="blind_test defaults to the blind report")
    parser.add_argument("--rows-output", type=Path, default=None, help="blind_test defaults to the blind rows file")
    args = parser.parse_args()

    if args.split == BLIND_SPLIT:
        # The same verification as the OCR scorer: sidecar, manifest claims and every image hash.
        manifest, manifest_bytes = load_blind_manifest(args.manifest)
    else:
        manifest_bytes = args.manifest.read_bytes()
        manifest = json.loads(manifest_bytes)
    manifest_sha = sha256_hex(manifest_bytes)
    require_full_scoring(args.split, args.limit)
    cache_dir = resolve_cache_dir(args.split, args.cache_dir, cord_default=DEFAULT_CACHE)
    destinations = resolve_destinations(
        args.split,
        {"output": args.output, "rows-output": args.rows_output},
        cord_defaults={"output": DEFAULT_OUTPUT, "rows-output": DEFAULT_ROWS},
        blind_defaults={"output": DEFAULT_BLIND_OUTPUT, "rows-output": DEFAULT_BLIND_ROWS},
        manifest_path=args.manifest,
        cache_dir=cache_dir,
    )
    output, rows_output = destinations["output"], destinations["rows-output"]
    fixtures = [f for f in manifest["fixtures"] if f["split"] == args.split]
    if args.split == "validation":
        fixtures = [f for f in fixtures if not f.get("excludedFromTuning")]

    scored_fixtures = fixtures[: args.limit] if args.limit else fixtures
    caches = _load_caches(args.ocr_specs, cache_dir, args.split, manifest_sha, scored_fixtures)
    summaries, all_rows = _merge_base(
        args.merge, output, rows_output, split=args.split, manifest_sha=manifest_sha, receipts=len(fixtures)
    )

    def _upsert(summary: dict[str, Any], key: str, rows: list[dict[str, Any]]) -> None:
        nonlocal summaries
        summaries = [
            s
            for s in summaries
            if not (
                s["ocr"] == summary["ocr"]
                and s["mode"] == summary["mode"]
                and s["extractor"] == summary["extractor"]
            )
        ]
        summaries.append(summary)
        all_rows[key] = rows

    shared_donut: Any = DonutExtractor() if "donut" in args.extractors else None
    if shared_donut is not None:
        shared_donut._eval_image_cache = {}
        # Donut is OCR-free on image; evaluate once on the images and reuse its parsed tree for OCR provenance checks.
        summary, rows = score_extractor(
            shared_donut,
            fixtures,
            args.manifest.parent,
            None,
            ocr_label="none (OCR-free)",
            mode="raw",
            needs_image=True,
            limit=args.limit,
        )
        _upsert(summary, "none/raw/donut", rows)
        print(json.dumps(summary), flush=True)

    for spec, cache in caches.items():
        ocr_name, mode = _split_spec(spec)
        for ext_name in args.extractors:
            if ext_name == "deterministic":
                ext: Any = DeterministicExtractor()
                needs_img = False
            elif ext_name == "donut":
                assert shared_donut is not None
                ext = shared_donut
                needs_img = False
            elif ext_name == "llm":
                ext = LlmExtractor(provider="ollama", model=args.ollama_model, use_vision=False, timeout=60.0)
                needs_img = False
            elif ext_name == "vlm":
                ext = LlmExtractor(provider="ollama", model=args.ollama_model, use_vision=True, timeout=60.0)
                needs_img = True
            else:
                raise ValueError(f"Unknown extractor: {ext_name}")
            summary, rows = score_extractor(
                ext,
                fixtures,
                args.manifest.parent,
                cache,
                ocr_label=ocr_name,
                mode=mode,
                needs_image=needs_img,
                limit=args.limit,
            )
            _upsert(summary, f"{ocr_name}/{mode}/{ext_name}", rows)
            print(json.dumps(summary), flush=True)

    rows_bytes = encode_json(all_rows)
    payload = {
        "dataset": manifest.get("dataset"),
        "manifestSha256": manifest_sha,
        "split": args.split,
        **(
            {"labelProvenance": manifest["provenanceCounts"], "disjointFrom": manifest["disjointFrom"]}
            if args.split == BLIND_SPLIT
            else {}
        ),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "rowsSha256": sha256_hex(rows_bytes),
        "results": summaries,
    }
    # Rows first and the summary that names them last, so the pair is replaced together or not at all.
    publish_files([(rows_output, rows_bytes), (output, encode_json(payload))])
    print(f"Wrote {output}")


if __name__ == "__main__":
    main()
