# Деплой на виртуалки и запуск серий экспериментов

Инструкция для развёртывания системы на 3 узлах и прогона экспериментальной
матрицы {RAG off/on} × {малая/большая модель}. Плейсхолдеры: `<VM1>` — адрес
ВМ со стендом, `<VM2>` — ВМ агента, `<MAC>` — MacBook с Ollama, `user` —
ssh-пользователь.

## Топология

```
ВМ-1 (стенд)              ВМ-2 (агент + Qdrant)          MacBook (ПК-3)
cloud-stand               cloud-agent                   Ollama
docker compose            .venv, python -m agent.main   OLLAMA_HOST=0.0.0.0
:9000 :9090 :3000 ◀────── .env: адреса ВМ-1 и MacBook   :11434
data/*.jsonl              Qdrant :6333 (localhost)      qwen3.5:4b | большая
                                                        nomic-embed-text
```

Оркестратор серий (`run_series.py`) запускается на ВМ-2 и управляет стендом
на ВМ-1 по ssh (`--stand-ssh`).

## 1. ВМ-1: стенд

```bash
git clone https://github.com/aaemelyanov1/cloud-stand && cd cloud-stand
docker compose build api          # сначала один образ — иначе гонка сборки
docker compose --profile load --profile logs --profile ui up -d
docker compose ps                 # все контейнеры Up/healthy

# firewall: только с ВМ-2
sudo ufw allow from <VM2> to any port 9000,9090,3000 proto tcp
```

Проверка с ВМ-2: `curl http://<VM1>:9000/healthz` → `{"ok":true}`.

## 2. MacBook: Ollama

```bash
launchctl setenv OLLAMA_HOST 0.0.0.0        # слушать сеть, затем перезапуск Ollama
launchctl setenv OLLAMA_CONTEXT_LENGTH 16384  # промпты с RAG ~4-10k токенов
ollama pull qwen3.5:4b                       # малая модель (E1/E2)
ollama pull <большая-модель>                 # E3/E4
ollama pull nomic-embed-text                 # embeddings для RAG
ollama list                                  # зафиксировать версии/digest в отчёт
caffeinate -s                                # не дать уснуть на время серий
```

Файрвол macOS: разрешить входящие на 11434 только с `<VM2>`.
Проверка с ВМ-2: `curl http://<MAC>:11434/v1/models`.

## 3. ВМ-2: агент

```bash
git clone https://github.com/aaemelyanov1/cloud-agent && cd cloud-agent
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
docker compose -f docker-compose.rag.yml up -d          # Qdrant

cp .env.example .env
# отредактировать .env:
#   LLM_BASE_URL=http://<MAC>:11434/v1
#   LLM_MODEL=qwen3.5:4b            # E1/E2; для E3/E4 — большая модель
#   LLM_TIMEOUT_S=300               # большая модель медленнее
#   SINK_URL=http://<VM1>:9000
#   PROMETHEUS_URL=http://<VM1>:9090
#   GRAFANA_URL=http://<VM1>:3000
#   RAG_QDRANT_URL=http://localhost:6333

.venv/bin/python scripts/check_env.py    # должно быть 4/4 OK
.venv/bin/python rag/index_corpus.py     # индексация корпуса (нужен при E2/E4)
```

SSH с ВМ-2 на ВМ-1 (для оркестратора):

```bash
ssh-keygen -t ed25519 && ssh-copy-id user@<VM1>
ssh user@<VM1> 'cd cloud-stand && docker compose ps'   # проверка
```

## 4. Запуск серий

Одна клетка ≈ 24 инцидента (8 сценариев × 3 повтора) ≈ 4,5 часа.
Перед каждой серией — `--reset` (чистит данные прошлых прогонов).

```bash
cd cloud-agent

# --- малая модель (если гоняется на ВМ; иначе — локально, без --stand-ssh) ---
LLM_MODEL=qwen3.5:4b .venv/bin/python scripts/run_series.py \
    --cell E1 --rag off --repeats 3 --reset --stand-ssh user@<VM1>
LLM_MODEL=qwen3.5:4b .venv/bin/python scripts/run_series.py \
    --cell E2 --rag on  --repeats 3 --reset --stand-ssh user@<VM1>

# --- большая модель (MacBook) ---
LLM_MODEL=<большая-модель> .venv/bin/python scripts/run_series.py \
    --cell E3 --rag off --repeats 3 --reset --stand-ssh user@<VM1>
LLM_MODEL=<большая-модель> .venv/bin/python scripts/run_series.py \
    --cell E4 --rag on  --repeats 3 --reset --stand-ssh user@<VM1>
```

Замечания:

- `LLM_REASONING_EFFORT=none` нужен малой thinking-модели; если большая модель
  отвечает ошибкой/пусто — запускать с `LLM_REASONING_EFFORT=` (пусто).
- Серия идёт часами: запускать в `tmux`/`screen` или под systemd.
- Артефакты каждой серии — `runs/<cell>_<timestamp>/` (манифест, jsonl,
  agent.log). Не удалять: это сырьё отчёта.

## 5. Оценка серии

```bash
.venv/bin/python scripts/evaluate.py --from-run runs/E3_<ts> \
    --export-judge runs/E3_<ts>/judge_input.jsonl \
    --json runs/E3_<ts>/summary.json
```

Считает: routing accuracy, time-to-verdict, evidence validity, калибровку
confidence, completeness, процессные и стоимостные метрики.

## 6. Root cause score: разметка и калибровка судьи

1. **Черновая разметка** — Claude размечает `judge_input.jsonl` всех серий
   (0/1/2 с обоснованием по каждой паре «expected/agent root cause»).
2. **Ревью человеком** — исследователь просматривает черновик и правит;
   после ревью разметка считается ручной.
3. **Калибровка Kimi** — те же пары (без оценок) отправляются Kimi с промптом
   судьи (ниже); сравнивается согласие с ручной разметкой (доля совпадений,
   цель ≥ 0.8). При расхождениях — уточнить промпт примерами.
4. **Полный прогон** — Kimi оценивает все пары всех клеток; оценки
   складываются в `judge_scores.jsonl`, средний балл по клетке идёт в отчёт.

Промпт судьи:

```
Ты — независимый эксперт, оценивающий качество определения первопричины
(root cause) инцидента. Для каждой пары ниже сравни "эталон" (истинная
причина с тестового стенда) и "вердикт агента" и поставь оценку:
2 — причина определена верно по сути (тот же механизм отказа);
1 — верная подсистема/направление, но механизм неточен или общий;
0 — причина неверна или указывает не на ту подсистему.
Оценивай только root cause, не команду и не доказательства.
Ответ — строго JSONL: {"incident_id": "...", "score": 0|1|2, "why": "..."}.

<пары из judge_input.jsonl>
```

## 7. Итоговая таблица

`summary.json` каждой клетки + средний root cause score → сводная таблица
4×N. Таблицу и интерпретацию можно собрать с Kimi, передав ей четыре
`summary.json` и оценки судьи; исходные числа брать только из файлов
(воспроизводимость), не из пересказа.

## 8. Troubleshooting

| Симптом | Причина / решение |
|---|---|
| Пустые/обрезанные ответы LLM | мало контекста: `OLLAMA_CONTEXT_LENGTH=16384` на MacBook |
| Таймауты LLM на большой модели | `LLM_TIMEOUT_S=300`+; проверить, не спит ли MacBook |
| Ошибка на `reasoning_effort` | `LLM_REASONING_EFFORT=` (пусто) |
| `ssh` спрашивает пароль в серии | `ssh-copy-id user@<VM1>`, проверить `ssh user@<VM1> true` |
| Вердикты «мимо инцидентов» в evaluate | маленькая пауза между инцидентами; `--pause 300` |
| RAG не влияет / ошибки Qdrant | `python rag/index_corpus.py`, `curl localhost:6333/collections` |
| Гонка сборки образов стенда | `docker compose build api` перед `up -d` |
