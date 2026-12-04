"""Оркестратор серии прогонов одной экспериментальной клетки.

Поднимает агента с нужным RAG_ENABLED, гоняет сценарии стенда по очереди
(каждый сценарий × repeats, порядок перемешан), ждёт вердикт, делает паузу
между инцидентами (чтобы алерты погасли), складывает артефакты в runs/<id>/.

Запуск (стенд должен быть поднят):
  python scripts/run_series.py --cell E1 --rag off --repeats 3
  python scripts/run_series.py --cell pilot --rag off \
      --scenarios db_degradation,worker_overload --repeats 1 --reset

Оценка результата: python scripts/evaluate.py --from-run runs/<id>
"""

import argparse
import json
import os
import random
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import httpx  # noqa: E402

ALL_SCENARIOS = [
    "db_degradation", "pool_exhaustion", "bad_deploy", "network_latency",
    "cache_outage", "worker_overload", "worker_memory_leak", "worker_crash",
]
REPO = Path(__file__).resolve().parent.parent


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def git(*args: str) -> str | None:
    try:
        return subprocess.run(["git", *args], cwd=REPO, capture_output=True,
                              text=True, check=True).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None


def decisions_count(sink_url: str) -> int:
    response = httpx.get(f"{sink_url}/decisions", params={"limit": 500}, timeout=10)
    response.raise_for_status()
    return len(response.json())


def wait_sink(sink_url: str, timeout_s: float = 60) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            if httpx.get(f"{sink_url}/healthz", timeout=5).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(2)
    raise SystemExit(f"sink {sink_url} недоступен — стенд поднят?")


def cleanup_chaos(stand_dir: Path) -> None:
    subprocess.run(["docker", "compose", "exec", "-T", "api",
                    "python", "scenarios.py", "--cleanup"],
                   cwd=stand_dir, capture_output=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cell", required=True, help="имя клетки, напр. E1 / E2")
    parser.add_argument("--rag", choices=["on", "off"], required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--scenarios", default="all",
                        help="список через запятую или all")
    parser.add_argument("--duration", type=int, default=300)
    parser.add_argument("--pause", type=int, default=300,
                        help="пауза между инцидентами, с; должна перекрывать "
                             "pre-window агента (240с), иначе телеметрия соседних "
                             "инцидентов смешивается")
    parser.add_argument("--verdict-extra", type=int, default=240,
                        help="сколько ждать вердикт после конца сценария, с")
    parser.add_argument("--reset", action="store_true",
                        help="очистить data/*.jsonl стенда и logs/ агента перед серией")
    parser.add_argument("--stand-dir", default=str(REPO.parent / "cloud-stand"))
    args = parser.parse_args()

    stand_dir = Path(args.stand_dir)
    sink_url = os.environ.get("SINK_URL", "http://localhost:9000")
    scenarios = (ALL_SCENARIOS if args.scenarios == "all"
                 else [s.strip() for s in args.scenarios.split(",")])
    for name in scenarios:
        if name not in ALL_SCENARIOS:
            raise SystemExit(f"неизвестный сценарий: {name}")

    run_id = f"{args.cell}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    run_dir = REPO / "runs" / run_id
    run_dir.mkdir(parents=True)

    if args.reset:
        for name in ("ground_truth.jsonl", "alerts.jsonl", "agent_decisions.jsonl"):
            path = stand_dir / "data" / name
            if path.exists():
                path.unlink()
        for name in ("incidents.jsonl", "llm_calls.jsonl"):
            path = REPO / "logs" / name
            if path.exists():
                path.unlink()
        print("данные прошлых прогонов очищены")

    wait_sink(sink_url)

    manifest = {
        "run_id": run_id,
        "cell": args.cell,
        "rag_enabled": args.rag == "on",
        "llm_model": os.environ.get("LLM_MODEL", "qwen3.5:4b"),
        "llm_base_url": os.environ.get("LLM_BASE_URL", "http://localhost:11434/v1"),
        "git_commit": git("rev-parse", "HEAD"),
        "corpus_tag": git("describe", "--tags", "--match", "corpus-*", "--always"),
        "scenarios_plan": [],
        "duration_s": args.duration,
        "pause_s": args.pause,
        "started_at": utc_now(),
    }

    # агент — подпроцесс с нужным RAG_ENABLED; cooldown перерасследования
    # увеличен, чтобы не срабатывать внутри штатного цикла «сценарий+пауза»
    env = dict(os.environ,
               RAG_ENABLED="true" if args.rag == "on" else "false",
               REINVESTIGATE_COOLDOWN_S=os.environ.get("REINVESTIGATE_COOLDOWN_S", "600"))
    agent_log = open(run_dir / "agent.log", "w", encoding="utf-8")
    agent = subprocess.Popen([sys.executable, "-m", "agent.main"], cwd=REPO,
                             env=env, stdout=agent_log, stderr=subprocess.STDOUT)
    time.sleep(5)
    if agent.poll() is not None:
        raise SystemExit(f"агент не стартовал, см. {run_dir / 'agent.log'}")

    plan = [s for _ in range(args.repeats)
            for s in random.sample(scenarios, len(scenarios))]
    manifest["scenarios_plan"] = plan
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    results = []
    try:
        for idx, scenario in enumerate(plan, 1):
            print(f"[{idx}/{len(plan)}] {scenario}: поломка на {args.duration}с...")
            before = decisions_count(sink_url)
            started = time.time()
            proc = subprocess.Popen(
                ["docker", "compose", "exec", "-T", "api",
                 "python", "scenarios.py", "--scenario", scenario,
                 "--duration", str(args.duration)],
                cwd=stand_dir, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            deadline = started + args.duration + args.verdict_extra
            got_verdict = False
            while time.time() < deadline:
                try:
                    if decisions_count(sink_url) > before:
                        got_verdict = True
                        break
                except httpx.HTTPError:
                    pass
                if proc.poll() is not None and time.time() > deadline - args.verdict_extra + 60:
                    # сценарий завершился, даём вердикту ещё минуту сверх цикла
                    pass
                time.sleep(10)
            proc.wait()
            cleanup_chaos(stand_dir)
            ttv = round(time.time() - started)
            results.append({"scenario": scenario, "verdict": got_verdict,
                            "wall_s": ttv})
            print(f"    вердикт: {'получен' if got_verdict else 'НЕ ПОЛУЧЕН'} "
                  f"({ttv}с от старта поломки)")
            if idx < len(plan):
                time.sleep(args.pause)
    except KeyboardInterrupt:
        print("прервано пользователем, собираю артефакты...")
        cleanup_chaos(stand_dir)
    finally:
        agent.terminate()
        try:
            agent.wait(timeout=10)
        except subprocess.TimeoutExpired:
            agent.kill()
        agent_log.close()

    manifest["finished_at"] = utc_now()
    manifest["results"] = results
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    for src, dst in [
        (stand_dir / "data" / "ground_truth.jsonl", "ground_truth.jsonl"),
        (stand_dir / "data" / "alerts.jsonl", "alerts.jsonl"),
        (stand_dir / "data" / "agent_decisions.jsonl", "agent_decisions.jsonl"),
        (REPO / "logs" / "incidents.jsonl", "incidents.jsonl"),
        (REPO / "logs" / "llm_calls.jsonl", "llm_calls.jsonl"),
    ]:
        if src.exists():
            shutil.copy(src, run_dir / dst)

    got = sum(1 for r in results if r["verdict"])
    print(f"\nсерия завершена: {got}/{len(results)} вердиктов, артефакты в {run_dir}")
    print(f"оценка: python scripts/evaluate.py --from-run {run_dir.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
