"""HTTP-клиенты разрешённых источников стенда mini-shop.

Разрешено: sink (алерты/вердикты), Prometheus API, Loki через Grafana proxy.
Запрещено (анти-утечка ответов): /chaos, toxiproxy API, ground_truth.jsonl.
"""
