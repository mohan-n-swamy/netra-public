"""Private, manual candidate experiment; never writes production results or reviews.

Auth: OPENAI_API_KEY, only with run --execute. Saved baseline answers are reused.
One unchanged photo pair per request prevents employee evidence contamination;
all 23 closed-choice checks share that request. No automatic provider retries.
"""
from __future__ import annotations

import argparse
import copy
import fcntl
import hashlib
import importlib.util
import json
import os
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from netra import appearance
from netra.eval.decisions_thresholds import MODELS, MODES, THRESHOLDS, _measure, eligible, validate_export, verdict

SEED = "netra-labelled-candidate-20261016-v1"
MAX_PEOPLE_PER_PARTITION = 20
TARGETS = ("shoe_sandal", "polish_scuffed")
MODEL_TAGS = {"gpt-4o": "gpt4o", "gpt-6-luna": "decisions"}


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def encoded(value: dict) -> bytes:
    return (json.dumps(value, sort_keys=True, allow_nan=False) + "\n").encode()


def write_private(path: Path, value: dict) -> None:
    payload = encoded(value)
    with path.open("xb") as target:
        os.fchmod(target.fileno(), 0o600)
        target.write(payload)
        target.flush()
        os.fsync(target.fileno())
    descriptor = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(descriptor)  # Persist the start marker's directory entry before a paid call.
    finally:
        os.close(descriptor)


def candidate_adapter(candidate: dict):
    """Load the existing scorer into isolated globals; production module stays intact."""
    base_path = Path(appearance.__file__).with_name("appearance_questions.json.example")
    if (candidate.get("base_registry_sha256") != digest(base_path.read_bytes())
            or candidate.get("base_rubric_version") != appearance.RUBRIC_VERSION
            or not candidate.get("candidate_version")
            or candidate["candidate_version"] == appearance.RUBRIC_VERSION
            or candidate.get("production_enabled") is not False):
        raise ValueError("Candidate base/version/experimental status invalid")
    spec = importlib.util.spec_from_file_location("netra.eval._candidate_adapter", appearance.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    overrides = candidate["question_overrides"]
    names = [q["name"] for q in overrides]
    if len(set(names)) != len(names) or set(names) - set(module._NAMES):
        raise ValueError("Candidate changes question identities")
    clean = {}
    for question in overrides:
        choices = question["choices"]
        if (question["type"] != "choice" or len(choices) != 3
                or {c["value"] for c in choices} != {"PRESENT", "ABSENT", "CANNOT_ASSESS"}):
            raise ValueError("Candidate changes answer schema")
        clean[question["name"]] = {key: copy.deepcopy(question[key])
                                   for key in ("type", "name", "instructions", "choices")}
    module.QUESTIONS = [clean.get(q["name"], copy.deepcopy(q)) for q in module.QUESTIONS]
    module.RUBRIC_VERSION = candidate["candidate_version"]
    module.INSTRUCTIONS = module.INSTRUCTIONS.replace(
        "NETRA APPEARANCE RUBRIC v" + appearance.RUBRIC_VERSION + ".",
        "NETRA APPEARANCE RUBRIC v" + module.RUBRIC_VERSION + ".", 1)
    module.INSTRUCTIONS += "\n\n" + candidate["shared_instruction_append"]
    return module


def partition_for(employee: str) -> str:
    return "calibration" if int(digest((SEED + "|split|" + employee).encode())[:2], 16) < 128 else "heldout"


def priority(case: dict) -> tuple[int, int, int]:
    labels = case["human"]["answers"]
    answers = case["models"]["gpt-6-luna"]["answers"]
    false_fail = sum(labels.get(q) == "PASS" and answers.get(q, {}).get("raw_verdict") == "FAIL"
                     for q in TARGETS)
    uncertain = sum(truth in {"PASS", "FAIL"} and verdict(answers.get(q, {}), "gpt-6-luna", .90) == "CANNOT_ASSESS"
                    for q, truth in labels.items() if q != "uploaded")
    positives = sum(truth == "FAIL" for q, truth in labels.items() if q != "uploaded")
    return false_fail, uncertain, positives


def prepare(source: Path, candidate_path: Path, directory: Path, people: int = 20, cohort: str | None = None) -> dict:
    if not 1 <= people <= MAX_PEOPLE_PER_PARTITION:
        raise ValueError("People per partition must be 1..20")
    if cohort not in {None, "At Home", "ServiceHub", "Other", "Unknown"}:
        raise ValueError("Unknown experiment category")
    payload = source.read_bytes()
    cases = validate_export(json.loads(payload))
    candidate = json.loads(candidate_path.read_text())
    candidate_adapter(candidate)
    by_employee = {}
    for case in cases:
        if cohort is not None and case.get("cohort", "Unknown") != cohort:
            continue
        if case["rubric_version"] != appearance.RUBRIC_VERSION:
            raise ValueError("Experiment requires current baseline rubric")
        if (case.get("human") and any(value in {"PASS", "FAIL"} for key, value in case["human"]["answers"].items()
                                      if key != "uploaded")
                and all(eligible(case["models"].get(model, {}))
                        and set(case["models"][model]["answers"]) == set(case["questions"]) for model in MODELS)):
            by_employee.setdefault(case["employee_key"], []).append(case)
    partitions = {"calibration": [], "heldout": []}
    # Assign every eligible employee before error targeting or case selection.
    for employee, choices in by_employee.items():
        partition = partition_for(employee)
        ordered = sorted(choices, key=lambda c: (c["audit_date"], str(c["evidence_id"])))
        selected = max(ordered, key=priority) if partition == "calibration" else ordered[0]
        partitions[partition].append(selected)
    for partition, selected in partitions.items():
        selected.sort(key=lambda c: digest((SEED + "|sample|" + c["employee_key"]).encode()))
        if partition == "calibration":
            selected.sort(key=priority, reverse=True)
            picked, quota = [], max(1, people * 2 // 5)
            for question in TARGETS:
                targeted = [c for c in selected if c not in picked and c["human"]["answers"].get(question) == "PASS"
                            and c["models"]["gpt-6-luna"]["answers"][question].get("raw_verdict") == "FAIL"]
                picked.extend(targeted[:min(quota, people - len(picked))])
            picked.extend([c for c in selected if c not in picked][:people - len(picked)])
            partitions[partition] = picked
        else:
            partitions[partition] = selected[:people]
    if not all(partitions.values()):
        raise ValueError("Need eligible labelled employees in both frozen partitions")
    manifest = {"schema_version": 1, "seed": SEED, "candidate": candidate, "cohort": cohort,
                "candidate_sha256": digest(encoded(candidate)), "source_sha256": digest(payload),
                "adapter_sha256": digest(Path(appearance.__file__).read_bytes()),
                "max_attempts": 2 * sum(map(len, partitions.values())), "partitions": partitions,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "truth_scope": "Historical human labels; focused labels are diagnostic, never independent population accuracy."}
    os.umask(0o077)
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    write_private(directory / "manifest.json", manifest)
    write_private(directory / "manifest-hash.json", {"sha256": digest(encoded(manifest))})
    return {"partitions": {key: len(value) for key, value in partitions.items()},
            "max_attempts": manifest["max_attempts"], "candidate": candidate["candidate_version"], "cohort": cohort}


def load_manifest(directory: Path) -> dict:
    payload = (directory / "manifest.json").read_bytes()
    expected = json.loads((directory / "manifest-hash.json").read_text())["sha256"]
    manifest = json.loads(payload)
    if (digest(payload) != expected or manifest["candidate_sha256"] != digest(encoded(manifest["candidate"]))
            or manifest["adapter_sha256"] != digest(Path(appearance.__file__).read_bytes())):
        raise ValueError("Frozen experiment identity changed")
    populations = [{c["employee_key"] for c in manifest["partitions"][key]} for key in ("calibration", "heldout")]
    if populations[0] & populations[1]:
        raise ValueError("Employee overlap across partitions")
    candidate_adapter(manifest["candidate"])
    return manifest


def paths(directory: Path, partition: str, index: int, model: str) -> tuple[Path, Path]:
    prefix = f"{partition}-{index:03d}-{MODEL_TAGS[model]}"
    return directory / (prefix + ".started.json"), directory / (prefix + ".result.json")


def saved_result(directory: Path, manifest: dict, partition: str, index: int, model: str):
    started, result_path = paths(directory, partition, index, model)
    if not started.exists():
        if result_path.exists():
            raise ValueError("Candidate artifact identity lacks a recorded attempt")
        return False, None
    attempt = json.loads(started.read_text())
    case = manifest["partitions"][partition][index]
    version = manifest["candidate"]["candidate_version"]
    if (attempt.get("candidate_sha256") != manifest["candidate_sha256"]
            or attempt.get("baseline_fingerprint") != case["request_fingerprint"]
            or attempt.get("candidate_version") != version or attempt.get("model") != model):
        raise ValueError("Candidate artifact identity differs from frozen experiment")
    if not result_path.exists():
        return True, None
    result = json.loads(result_path.read_text())
    if (result.get("request_fingerprint") != attempt["request_fingerprint"]
            or result.get("rubric_version") != version or result.get("model") != model):
        raise ValueError("Candidate artifact identity differs from recorded attempt")
    return True, result


def load_photos(case: dict) -> tuple[bytes | None, bytes | None]:
    from web import db
    with db.conn() as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        row = connection.execute("""SELECT rubric_version,request_fingerprint,full_image,nails_image
            FROM netra.audit_evidence WHERE id=%s""", (case["evidence_id"],)).fetchone()
    if not row or any(row[key] != case[key] for key in ("rubric_version", "request_fingerprint")):
        raise ValueError("Frozen evidence lookup mismatch")
    return tuple(bytes(row[key]) if row[key] is not None else None for key in ("full_image", "nails_image"))


def run(directory: Path, partition: str, *, execute: bool, max_calls: int,
        photo_loader=load_photos, score=None, api_key: str | None = None) -> dict:
    manifest = load_manifest(directory)
    if partition not in manifest["partitions"] or not 1 <= max_calls <= manifest["max_attempts"]:
        raise ValueError("Invalid partition or explicit call ceiling")
    selected = manifest["partitions"][partition]
    if not execute:
        return {"status": "dry_run", "partition": partition, "cases": len(selected),
                "max_new_calls": max_calls, "experiment_max_attempts": manifest["max_attempts"]}
    key = api_key if api_key is not None else os.environ.get("OPENAI_API_KEY")
    if not key:
        raise ValueError("OPENAI_API_KEY required for explicit execution")
    adapter = candidate_adapter(manifest["candidate"])
    scorer = score or adapter.score_pair
    # Serial execution plus an exclusive lock bounds calls and avoids duplicate billing.
    with (directory / "run.lock").open("a") as lock:
        os.fchmod(lock.fileno(), 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if partition == "heldout":
            for index, _ in enumerate(manifest["partitions"]["calibration"]):
                for model in MODELS:
                    _, result = saved_result(directory, manifest, "calibration", index, model)
                    if result is None or not eligible(result):
                        raise ValueError("Complete successful calibration before opening held-out trial")
        attempted = len(list(directory.glob("*.started.json")))
        calls, cached, blocked = 0, 0, {}
        for index, case in enumerate(selected):
            photos = None
            for model in MODELS:
                started, result_path = paths(directory, partition, index, model)
                already_started, _ = saved_result(directory, manifest, partition, index, model)
                if already_started:
                    cached += 1  # Includes unknown interrupted calls: never replay silently.
                    continue
                if model in blocked or calls >= max_calls or attempted >= manifest["max_attempts"]:
                    continue
                if photos is None:
                    photos = photo_loader(case)
                    if appearance.request_fingerprint(*photos) != case["request_fingerprint"] or not any(photos):
                        raise ValueError("Original photo bytes do not reproduce baseline identity")
                fingerprint = adapter.request_fingerprint(*photos)
                write_private(started, {"model": model, "candidate_version": adapter.RUBRIC_VERSION,
                    "request_fingerprint": fingerprint, "baseline_fingerprint": case["request_fingerprint"],
                    "candidate_sha256": manifest["candidate_sha256"],
                    "started_at": datetime.now(timezone.utc).isoformat(), "cost_scope": "experiment_only"})
                attempted += 1
                calls += 1
                result = scorer(*photos, model, api_key=key)
                if (result["request_fingerprint"] != fingerprint or result["rubric_version"] != adapter.RUBRIC_VERSION
                        or result["model"] != model):
                    raise ValueError("Candidate response identity mismatch; attempt remains unresolved")
                write_private(result_path, result)
                if result.get("error") in appearance.PROVIDER_LIMIT_ERRORS:
                    blocked[model] = result["error"]
        return {"status": "completed_invocation", "partition": partition, "new_attempts": calls,
                "already_attempted": cached, "blocked_models": blocked,
                "experiment_attempts": attempted, "production_writes": 0}


def comparison(directory: Path) -> dict:
    manifest = load_manifest(directory)
    output = {"candidate": manifest["candidate"]["candidate_version"], "cohort": manifest.get("cohort"), "partitions": {},
              "cost_scope": "Experimental calls only; excluded from production attempt ledger/spend.",
              "limitations": [manifest["truth_scope"],
                  "Historical held-out people test this frozen candidate, not prospective population accuracy.",
                  "Labels retain their original rubric identity; comparison assumes unchanged SOP semantics.",
                  "Model denominators may differ when calls fail; compare matched counts before ranking.",
                  "No threshold, provider, question or penalty is promoted by this report."]}
    for partition, cases in manifest["partitions"].items():
        groups, costs = {}, Counter()
        for index, case in enumerate(cases):
            for model in MODELS:
                started, result = saved_result(directory, manifest, partition, index, model)
                if not started:
                    costs["not_attempted"] += 1
                    continue
                costs["attempted"] += 1
                if result is None:
                    costs["unknown_usage_attempts"] += 1
                    continue
                costs["api_calls"] += bool(result["api_called"])
                costs["unknown_usage_attempts"] += not result["usage_known"]
                costs["recorded_usd"] += Decimal(result["cost_usd"])
                if not eligible(result):
                    costs["failed_results"] += 1
                    continue
                group = MODES[case["human"]["review_mode"]]
                groups.setdefault((model, group), []).append((case, result))
        models = {}
        for (model, group), rows in groups.items():
            thresholds = {}
            for threshold in THRESHOLDS:
                original, changed, per_question = [], [], {}
                corrected = introduced = 0
                for case, result in rows:
                    for question in case["questions"]:
                        truth = case["human"]["answers"].get(question)
                        before = case["models"][model]["answers"].get(question, {})
                        after = result["answers"].get(question, {})
                        raw_before = before.get("raw_verdict") if not before.get("error") else None
                        raw_after = after.get("raw_verdict") if not after.get("error") else None
                        old = (raw_before, verdict(before, model, threshold), truth)
                        new = (raw_after, verdict(after, model, threshold), truth)
                        original.append(old)
                        changed.append(new)
                        bucket = per_question.setdefault(question, {"baseline": [], "candidate": []})
                        bucket["baseline"].append(old)
                        bucket["candidate"].append(new)
                        if truth in {"PASS", "FAIL"}:
                            corrected += raw_before != truth and raw_after == truth
                            introduced += raw_before == truth and raw_after != truth
                thresholds[f"{threshold:.2f}"] = {
                    "baseline": _measure(original), "candidate": _measure(changed),
                    "raw_errors_or_abstentions_corrected": corrected,
                    "raw_errors_or_abstentions_introduced": introduced,
                    "per_question": {q: {key: _measure(cells) for key, cells in values.items()}
                                     for q, values in sorted(per_question.items())}}
            models.setdefault(model, {})[group] = {"matched_cases": len(rows), "thresholds": thresholds}
        costs["recorded_usd"] = str(costs.get("recorded_usd", Decimal(0)))
        output["partitions"][partition] = {"selected_people": len(cases), "costs": dict(costs), "models": models}
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare_args = commands.add_parser("prepare")
    prepare_args.add_argument("--input", type=Path, required=True)
    prepare_args.add_argument("--candidate", type=Path, required=True)
    prepare_args.add_argument("--directory", type=Path, required=True)
    prepare_args.add_argument("--people-per-partition", type=int, default=20)
    prepare_args.add_argument("--cohort", choices=("At Home", "ServiceHub", "Other", "Unknown"))
    run_args = commands.add_parser("run")
    run_args.add_argument("--directory", type=Path, required=True)
    run_args.add_argument("--partition", choices=("calibration", "heldout"), required=True)
    run_args.add_argument("--execute", action="store_true")
    run_args.add_argument("--max-calls", type=int, required=True)
    report_args = commands.add_parser("report")
    report_args.add_argument("--directory", type=Path, required=True)
    report_args.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        result = prepare(args.input, args.candidate, args.directory, args.people_per_partition, args.cohort)
    elif args.command == "run":
        result = run(args.directory, args.partition, execute=args.execute, max_calls=args.max_calls)
    else:
        result = comparison(args.directory)
        write_private(args.output, result)
        # Terminal output contains aggregates only, never employee/evidence identifiers.
        result = {**result, "partitions": {part: {**data, "models": {
            model: {group: {"matched_cases": item["matched_cases"], **{
                key: value for key, value in item["thresholds"]["0.90"].items() if key != "per_question"}}
                for group, item in groups.items()} for model, groups in data["models"].items()}}
            for part, data in result["partitions"].items()}}
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Never leak database messages, private IDs, provider bodies or credentials.
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}))
        raise SystemExit(2) from None
