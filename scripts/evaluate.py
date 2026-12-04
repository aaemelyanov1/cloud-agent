"""Оценка серии прогонов: джойн ground truth стенда с вердиктами агента.

Считает метрики из AGENTS.md: routing accuracy, time-to-verdict, evidence
validity, confidence calibration, completeness + процессные (вызовы LLM,
токены, согласие специалистов) по транскриптам агента.

Джойн по времени: вердикт относится к инциденту, если received_at попадает
в [started_at, finished_at + grace]. Транскрипт агента связывается с вердиктом
по incident_id агента (он же в payload вердикта).

Запуск:
  python scripts/evaluate.py                          # по живым данным
  python scripts/evaluate.py --from-run runs/E1_...   # по артефактам серии
  python scripts/evaluate.py --export-judge judge.jsonl
"""

import argparse
import json
import statistics
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# алерты стенда (monitoring/alerts.yml) — для строгой проверки evidence
KNOWN_ALERTS = {
    "HighErrorRate", "HighLatencyP95", "DBPoolSaturation", "DBPoolWaiting",
    "DBConnectionsHigh", "QueueBacklog", "CacheLatencyHigh", "ServiceDown",
    "WorkerCPUHigh", "WorkerMemoryHigh",
}

GRACE_S = 120  # вердикт может прийти чуть позже finished_at


def parse_iso(value: str) -> float:
    from datetime import datetime
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def read_jsonl(path: Path) -> list[dict]:
    if not path or not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


def load_incidents(path: Path) -> list[dict]:
    incidents: dict[str, dict] = {}
    for record in read_jsonl(path):
        iid = record.get("incident_id")
        if record.get("event") == "started":
            incidents[iid] = {
                "incident_id": iid,
                "scenario": record.get("scenario"),
                "expected_team": record.get("expected_team"),
                "expected_root_cause": record.get("expected_root_cause"),
                "started_at": parse_iso(record["started_at"]),
                "duration_s": record.get("duration_s", 0),
                "finished_at": None,
            }
        elif record.get("event") == "finished" and iid in incidents:
            incidents[iid]["finished_at"] = parse_iso(record["finished_at"])
    for inc in incidents.values():  # «сироты» без finished
        if inc["finished_at"] is None:
            inc["finished_at"] = inc["started_at"] + inc["duration_s"]
    return sorted(incidents.values(), key=lambda i: i["started_at"])


def match_decisions(incidents: list[dict], decisions: list[dict],
                    grace: float) -> tuple[list[dict], list[dict]]:
    """Каждый вердикт — максимум одному инциденту; у инцидента — первый вердикт."""
    for inc in incidents:
        inc["decision"] = None
        inc["extra_decisions"] = 0
    unmatched = []
    for decision in sorted(decisions, key=lambda d: d.get("received_at", 0)):
        received = decision.get("received_at", 0)
        target = next(
            (inc for inc in incidents
             if inc["started_at"] <= received <= inc["finished_at"] + grace),
            None,
        )
        if target is None:
            unmatched.append(decision)
        elif target["decision"] is None:
            target["decision"] = decision
        else:
            target["extra_decisions"] += 1
    return incidents, unmatched


def telemetry_blob(transcript: dict) -> str:
    parts = [transcript.get("passport") or "", transcript.get("context_table") or "",
             transcript.get("context_findings") or "", transcript.get("log_findings") or ""]
    return "\n".join(parts).lower()


def check_evidence(evidence: list[str], incident: dict, alerts: list[dict],
                   transcript: dict | None) -> dict:
    """Классификация каждой строки evidence:
    alert_ok / alert_bad — по alerts.jsonl окна инцидента;
    text_ok / text_bad — по данным, которые реально видел агент (транскрипт);
    unverifiable — транскрипта нет."""
    window_alerts = {
        (a.get("labels") or {}).get("alertname")
        for a in alerts
        if a.get("status") == "firing"
        and incident["started_at"] - 60 <= a.get("received_at", 0)
        <= incident["finished_at"] + GRACE_S
    }
    blob = telemetry_blob(transcript) if transcript else None
    results = []
    for item in evidence:
        text = str(item)
        named = [a for a in KNOWN_ALERTS if a.lower() in text.lower()]
        if named:
            ok = all(a in window_alerts for a in named)
            results.append(("alert_ok" if ok else "alert_bad", text))
        elif blob is None:
            results.append(("unverifiable", text))
        else:
            words = [w.strip(".,;:()[]«»\"'").lower() for w in text.split()]
            words = [w for w in words if len(w) >= 4]
            if not words:
                results.append(("unverifiable", text))
                continue
            hits = sum(1 for w in words if w in blob)
            ok = text.lower() in blob or hits / len(words) >= 0.6
            results.append(("text_ok" if ok else "text_bad", text))
    return {
        "total": len(results),
        "valid": sum(1 for s, _ in results if s in ("alert_ok", "text_ok")),
        "invalid": [t for s, t in results if s in ("alert_bad", "text_bad")],
        "unverifiable": sum(1 for s, _ in results if s == "unverifiable"),
    }


def completeness(decision: dict) -> bool:
    return bool(
        decision.get("team") and decision.get("root_cause")
        and decision.get("evidence") and decision.get("actions")
        and decision.get("confidence") is not None
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--from-run", help="каталог runs/<id> с артефактами серии")
    parser.add_argument("--stand-data", default="../cloud-stand/data")
    parser.add_argument("--logs", default="logs")
    parser.add_argument("--grace", type=float, default=GRACE_S)
    parser.add_argument("--export-judge", help="выгрузить пары для LLM-судьи (jsonl)")
    parser.add_argument("--json", dest="json_out", help="сводка в JSON-файл")
    args = parser.parse_args()

    if args.from_run:
        base = Path(args.from_run)
        gt_path = base / "ground_truth.jsonl"
        dec_path = base / "agent_decisions.jsonl"
        alerts_path = base / "alerts.jsonl"
        tr_path = base / "incidents.jsonl"
        llm_path = base / "llm_calls.jsonl"
    else:
        stand = Path(args.stand_data)
        logs = Path(args.logs)
        gt_path = stand / "ground_truth.jsonl"
        dec_path = stand / "agent_decisions.jsonl"
        alerts_path = stand / "alerts.jsonl"
        tr_path = logs / "incidents.jsonl"
        llm_path = logs / "llm_calls.jsonl"

    incidents = load_incidents(gt_path)
    decisions = read_jsonl(dec_path)
    alerts = read_jsonl(alerts_path)
    transcripts = {t.get("incident_id"): t for t in read_jsonl(tr_path)}
    llm_calls = read_jsonl(llm_path)

    if not incidents:
        print(f"инцидентов нет в {gt_path}")
        return 1
    incidents, unmatched = match_decisions(incidents, decisions, args.grace)

    rows = []
    for inc in incidents:
        dec = inc["decision"]
        row = {
            "incident_id": inc["incident_id"],
            "scenario": inc["scenario"],
            "expected_team": inc["expected_team"],
            "started_at": inc["started_at"],
        }
        if dec is None:
            row["verdict"] = "MISS"
            rows.append(row)
            continue
        transcript = transcripts.get(dec.get("incident_id"))
        ev = check_evidence(dec.get("evidence") or [], inc, alerts, transcript)
        calls = []
        if transcript:
            t0, t1 = transcript["started"], transcript["started"] + transcript.get("elapsed_s", 0) + 5
            calls = [c for c in llm_calls if t0 <= c.get("ts", 0) <= t1]
        opinions = (transcript or {}).get("opinions") or []
        teams = {o.get("team") for o in opinions if not o.get("error") and o.get("team")}
        row.update({
            "verdict": "OK" if dec.get("team") == inc["expected_team"] else "WRONG",
            "team": dec.get("team"),
            "confidence": dec.get("confidence"),
            "ttv_s": round(dec.get("received_at", 0) - inc["started_at"]),
            "root_cause": dec.get("root_cause"),
            "expected_root_cause": inc["expected_root_cause"],
            "complete": completeness(dec),
            "evidence_total": ev["total"],
            "evidence_valid": ev["valid"],
            "evidence_invalid": ev["invalid"],
            "evidence_unverifiable": ev["unverifiable"],
            "pipeline_s": (transcript or {}).get("elapsed_s"),
            "llm_calls": len(calls) or None,
            "tokens_in": sum(c.get("prompt_tokens") or 0 for c in calls) or None,
            "tokens_out": sum(c.get("completion_tokens") or 0 for c in calls) or None,
            "specialists_agree": (len(teams) == 1) if teams else None,
            "extra_decisions": inc["extra_decisions"],
        })
        rows.append(row)

    answered = [r for r in rows if r["verdict"] != "MISS"]
    correct = [r for r in answered if r["verdict"] == "OK"]
    wrong = [r for r in answered if r["verdict"] == "WRONG"]

    def mean(values):
        values = [v for v in values if v is not None]
        return round(statistics.mean(values), 3) if values else None

    ev_total = sum(r["evidence_total"] for r in answered)
    ev_valid = sum(r["evidence_valid"] for r in answered)
    ev_unver = sum(r["evidence_unverifiable"] for r in answered)

    summary = {
        "incidents_total": len(rows),
        "answered": len(answered),
        "missed": len(rows) - len(answered),
        "unmatched_decisions": len(unmatched),
        "routing_accuracy": round(len(correct) / len(answered), 3) if answered else None,
        "time_to_verdict_s": {
            "mean": mean([r["ttv_s"] for r in answered]),
            "median": statistics.median([r["ttv_s"] for r in answered]) if answered else None,
            "max": max((r["ttv_s"] for r in answered), default=None),
        },
        "confidence": {
            "correct_mean": mean([r["confidence"] for r in correct]),
            "wrong_mean": mean([r["confidence"] for r in wrong]),
        },
        "evidence_validity": round(ev_valid / (ev_total - ev_unver), 3)
                             if ev_total - ev_unver else None,
        "evidence_unverifiable_share": round(ev_unver / ev_total, 3) if ev_total else None,
        "completeness": round(sum(1 for r in answered if r["complete"]) / len(answered), 3)
                        if answered else None,
        "llm_calls_per_incident": mean([r["llm_calls"] for r in answered]),
        "tokens_in_per_incident": mean([r["tokens_in"] for r in answered]),
        "tokens_out_per_incident": mean([r["tokens_out"] for r in answered]),
        "pipeline_s_mean": mean([r["pipeline_s"] for r in answered]),
        "specialists_agreement": round(
            sum(1 for r in answered if r.get("specialists_agree")) /
            max(1, sum(1 for r in answered if r.get("specialists_agree") is not None)), 3),
    }

    print(f"\n=== Сводка ({len(rows)} инцидентов) ===")
    print(f"покрытие: {summary['answered']}/{summary['incidents_total']} "
          f"(пропущено {summary['missed']}, вердиктов вне инцидентов: {len(unmatched)})")
    print(f"routing accuracy: {summary['routing_accuracy']}")
    ttv = summary["time_to_verdict_s"]
    print(f"time-to-verdict: mean {ttv['mean']}с, median {ttv['median']}с, max {ttv['max']}с")
    print(f"confidence: верные {summary['confidence']['correct_mean']} / "
          f"неверные {summary['confidence']['wrong_mean']}")
    print(f"evidence validity: {summary['evidence_validity']} "
          f"(не подтверждено {sum(len(r.get('evidence_invalid') or []) for r in answered)}, "
          f"unverifiable {ev_unver} из {ev_total})")
    print(f"completeness: {summary['completeness']}")
    print(f"процесс: LLM-вызовов {summary['llm_calls_per_incident']}/инцидент, "
          f"токены in/out {summary['tokens_in_per_incident']}/{summary['tokens_out_per_incident']}, "
          f"граф {summary['pipeline_s_mean']}с, согласие специалистов "
          f"{summary['specialists_agreement']}")

    print("\n=== По инцидентам ===")
    for r in rows:
        if r["verdict"] == "MISS":
            print(f"  {r['incident_id']} {r['scenario']:20s} MISS")
            continue
        flag = "OK   " if r["verdict"] == "OK" else "WRONG"
        print(f"  {r['incident_id']} {r['scenario']:20s} {flag} team={r['team']:9s} "
              f"conf={r['confidence']:.2f} ttv={r['ttv_s']}с ev={r['evidence_valid']}/{r['evidence_total']}")

    if args.export_judge:
        with open(args.export_judge, "w", encoding="utf-8") as handle:
            for r in answered:
                handle.write(json.dumps({
                    "incident_id": r["incident_id"],
                    "scenario": r["scenario"],
                    "expected_root_cause": r["expected_root_cause"],
                    "agent_root_cause": r["root_cause"],
                    "team_correct": r["verdict"] == "OK",
                    "judge_score": None,  # 0/1/2 — заполняет судья/разметка
                }, ensure_ascii=False) + "\n")
        print(f"\nпары для судьи: {args.export_judge} ({len(answered)})")

    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        print(f"сводка: {args.json_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
