# cloud-agent

Мультиагентная система разбора инцидентов стенда **mini-shop**: по алерту собирает
телеметрию (Prometheus, Loki), определяет ответственную команду
(`database` / `network` / `compute` / `platform`), первопричину, уверенность,
доказательства и первые действия — и отправляет вердикт в sink стенда
(`POST /decisions`).

## Как устроено

Оркестрация — **LangGraph**, все роли работают над одним LLM-клиентом
(OpenAI-compatible HTTP API, по умолчанию Ollama с локальной qwen3.5:4b;
переезд на LiteLLM/другую модель — только переменные окружения):

```
алерты sink ─▶ intake ─▶ log_agent ∥ context_agent ∥ rag_retriever
                              ▼
              специалисты: database ∥ network ∥ compute
                              ▼
                    coordinator ─▶ routing ─▶ POST /decisions
```

- `intake` и `routing` детерминированы (дедупликация алертов, валидация и
  доставка вердикта); LLM — только для интерпретации телеметрии.
- Каждый LLM-вызов логируется в `logs/llm_calls.jsonl` (роль, модель, токены,
  латентность) — метрики стоимости и воспроизводимость.
- Транскрипты разборов инцидентов — в `logs/incidents.jsonl`.
- RAG переключается флагом `RAG_ENABLED`: ретривер ищет по корпусу знаний
  (топология, каталог алертов, runbooks, синтетические постмортемы) в Qdrant,
  embeddings — через тот же OpenAI-compatible провайдер.

## Требования

- Python ≥ 3.10;
- доступный OpenAI-compatible endpoint (например, Ollama с `qwen3.5:4b`);
- поднятый стенд mini-shop (sink, Prometheus, Grafana/Loki).

## Установка и запуск

```bash
python -m venv .venv
pip install -r requirements.txt
cp .env.example .env          # при необходимости поправьте адреса

python scripts/check_env.py   # проверка: LLM, sink, Prometheus, Grafana/Loki
python -m agent.main          # цикл поллинга алертов и разбор инцидентов
```

Агент работает в pull-модели: опрашивает `GET /alerts`, копит новые
firing-алерты в «дело инцидента» (окно сбора `INCIDENT_COLLECT_S`), запускает
граф и пишет вердикт в `POST /decisions`. Если алерты продолжают гореть спустя
`REINVESTIGATE_COOLDOWN_S` после вердикта, агент открывает дело заново — так
ловятся новые инциденты, скрывшиеся под непрерывно firing-алертом старого.

### Веб-интерфейс (демо)

Вместе с агентом поднимается веб-дашборд (`UI_ENABLED=true`, порт `UI_PORT`,
по умолчанию http://localhost:8080): живой статус разбора (этапы пайплайна,
мнения специалистов), итоговый вердикт, технические детали (таблица метрик,
выжимка логов) и история инцидентов сессии. События также пишутся в
`logs/events.jsonl`.

## Структура

```
agent/
  config.py         # pydantic-settings, вся конфигурация из env
  llm.py            # OpenAI-compatible клиент + лог вызовов
  clients/          # HTTP-клиенты стенда: sink, Prometheus, Loki
  state.py          # состояние графа
  prompts.py        # системные промпты ролей
  rag.py            # ретривер: Qdrant (RAG on) / Null (RAG off)
  nodes/            # intake, telemetry, specialists, coordinator, routing
  graph.py          # сборка LangGraph
  main.py           # цикл поллинга и менеджер инцидентов
rag/
  corpus/           # корпус знаний (runbooks, постмортемы, топология, каталог алертов)
  index_corpus.py   # чанкинг → embeddings → Qdrant
docker-compose.rag.yml  # Qdrant
scripts/
  check_env.py      # проверка доступности LLM и стенда
```

## Эксперименты

Матрица: {RAG off / RAG on} × {малая / большая модель}. Оценка — джойном
`ground_truth.jsonl` × `agent_decisions.jsonl` стенда: routing accuracy,
root cause score, time-to-verdict, evidence validity, калибровка confidence.

### Включение RAG

```bash
docker compose -f docker-compose.rag.yml up -d   # Qdrant
ollama pull nomic-embed-text                     # embed-модель (один раз)
python rag/index_corpus.py                       # индексация корпуса
RAG_ENABLED=true python -m agent.main            # агент с RAG
```

Корпус (`rag/corpus/`) фиксируется git-тегом до серии прогонов; после
изменения корпуса индексацию нужно повторить.

### Серия прогонов и оценка

```bash
# серия одной клетки (стенд поднят; агент поднимается оркестратором сам)
python scripts/run_series.py --cell E1 --rag off --repeats 3 --reset
python scripts/run_series.py --cell E2 --rag on  --repeats 3 --reset

# метрики по артефактам серии
python scripts/evaluate.py --from-run runs/E1_<timestamp> --export-judge judge.jsonl
```

Оркестратор гоняет 8 сценариев × repeats с паузами между инцидентами,
пишет манифест (клетка, модель, коммит, тег корпуса) и копирует артефакты
в `runs/<id>/`. `evaluate.py` джойнит ground truth с вердиктами по времени
и считает routing accuracy, time-to-verdict, evidence validity, калибровку
confidence, completeness и процессные метрики; `--export-judge` выгружает
пары «ожидалось/получено» для LLM-судьи (root cause score 0/1/2).

Развёртывание на виртуалках, большая модель на MacBook и порядок серий —
в [DEPLOY.md](DEPLOY.md).
