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
- RAG заложен интерфейсом ретривера и флагом `RAG_ENABLED` (по умолчанию
  выключен — конфигурация E1).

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

## Структура

```
agent/
  config.py         # pydantic-settings, вся конфигурация из env
  llm.py            # OpenAI-compatible клиент + лог вызовов
  clients/          # HTTP-клиенты стенда: sink, Prometheus, Loki
  state.py          # состояние графа
  prompts.py        # системные промпты ролей
  rag.py            # интерфейс ретривера (+ заглушка для E1)
  nodes/            # intake, telemetry, specialists, coordinator, routing
  graph.py          # сборка LangGraph
  main.py           # цикл поллинга и менеджер инцидентов
scripts/
  check_env.py      # проверка доступности LLM и стенда
```

## Эксперименты

Матрица: E1 — код без RAG, E2 — код + RAG. Оценка — джойном
`ground_truth.jsonl` × `agent_decisions.jsonl` стенда: routing accuracy,
root cause score, time-to-verdict, evidence validity, калибровка confidence.
