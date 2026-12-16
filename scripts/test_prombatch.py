#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Проверка приёма батчей Prometheus Alertmanager / vmalert."""

import asyncio
import os
import shutil
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
os.chdir(PROJECT_ROOT)

os.environ["LOG_DIR"] = "logs_pb"
os.environ["STATE_FILE"] = "bs_pb.json"
os.environ["OUTBOX_FILE"] = "ob_pb.json"
os.environ["DELIVERED_FILE"] = "dl_pb.json"
os.environ["LOCAL_ADMIN_PASSWORD_FILE"] = "la_pb.txt"
os.environ["ADMIN_MODE"] = "strict"
os.environ["ADMIN_IDS"] = "admin@example.com"
os.environ["METRICS_ENABLED"] = "false"
os.environ["BACKUP_ENABLED"] = "false"
os.environ.setdefault("WEBUI_AUTH", "none")

FAILED = []

# Реальный payload Alertmanager — как приходит на практике
REAL_PAYLOAD = {
    "receiver": "webhook",
    "status": "firing",
    "alerts": [{
        "status": "firing",
        "labels": {
            "alertname": "Test",
            "dc": "eu-west-1",
            "instance": "localhost:9090",
            "job": "prometheus24",
        },
        "annotations": {"description": "some description"},
        "startsAt": "2018-08-03T09:52:26.739266876+02:00",
        "endsAt": "0001-01-01T00:00:00Z",
        "generatorURL": "http://example.com:9090/graph",
    }],
    "groupLabels": {"alertname": "Test", "job": "prometheus24"},
    "commonLabels": {
        "alertname": "Test",
        "dc": "eu-west-1",
        "instance": "localhost:9090",
        "job": "prometheus24",
    },
    "commonAnnotations": {"description": "some description"},
    "externalURL": "http://example.com:9093",
    "version": "4",
    "groupKey": '{}:{alertname="Test", job="prometheus24"}',
}


def check(cond: bool, title: str, detail: str = "") -> None:
    print(("  ✅ " if cond else "  ❌ ") + title + ("" if cond else f" {detail}"))
    if not cond:
        FAILED.append(title)


def cleanup():
    for name in ("logs_pb", "bs_pb.json", "ob_pb.json", "dl_pb.json", "la_pb.txt"):
        p = Path(name)
        if p.is_file():
            p.unlink()
        elif p.is_dir():
            shutil.rmtree(p, ignore_errors=True)


def make_batch(alerts, status="firing", group_key="grp"):
    return {"status": status, "alerts": alerts, "groupKey": group_key, "version": "4"}


def make_alert(name, instance, status="firing", severity="", fingerprint="", summary=""):
    alert = {
        "status": status,
        "labels": {"alertname": name, "instance": instance},
        "annotations": {"summary": summary or f"Текст для {name}"},
        "startsAt": "2026-11-19T10:00:00Z",
        "endsAt": "0001-01-01T00:00:00Z",
    }
    if severity:
        alert["labels"]["severity"] = severity
    if fingerprint:
        alert["fingerprint"] = fingerprint
    return alert


async def main() -> int:
    # Подмена SDK ДО импорта приложения: runner.py берёт Bot из trueconf
    # на уровне модуля, и поздняя заглушка не подхватилась бы.
    from test_smoke import install_stub_sdk

    install_stub_sdk()

    from tcbot.prombatch import (
        PromAlert, alert_text, group_summary, is_batch, parse_batch,
    )

    print("1) Распознавание батча")
    check(is_batch(REAL_PAYLOAD), "реальный payload распознан")
    check(not is_batch({"message": "обычный текст"}), "одиночное сообщение — не батч")
    check(not is_batch({"alerts": []}), "пустой массив — не батч")
    check(not is_batch({"status": "firing"}), "без alerts — не батч")
    check(not is_batch([]), "массив вместо объекта — не батч")

    print("\n2) Разбор реального payload")
    alerts = parse_batch(REAL_PAYLOAD)
    check(len(alerts) == 1, "разобран один алерт", str(len(alerts)))
    if alerts:
        a = alerts[0]
        check(a.status == "PROBLEM", "статус firing → PROBLEM", a.status)
        check(a.alert_name == "Test", "имя алерта", a.alert_name)
        check(a.instance == "localhost:9090", "хост", a.instance)
        check(a.body == "some description", "описание", a.body)
        # Отпечаток включает различающие метки: у этого алерта это dc и job
        check(a.fingerprint.startswith("Test|instance=localhost:9090"),
              "отпечаток из alertname+instance", a.fingerprint)
        check("Test localhost:9090" == a.title, "заголовок", a.title)

    print("\n3) Батч из нескольких алертов")
    multi = make_batch([
        make_alert("DiskFull", "srv-01", severity="critical", fingerprint="fp1"),
        make_alert("HighCPU", "srv-02", severity="warning", fingerprint="fp2"),
        make_alert("MemLow", "srv-03", severity="info", fingerprint="fp3"),
    ])
    parsed = parse_batch(multi)
    check(len(parsed) == 3, "все три алерта разобраны", str(len(parsed)))
    check(parsed[0].severity == "High", "critical → High", parsed[0].severity)
    check(parsed[1].severity == "Warning", "warning → Warning", parsed[1].severity)
    check(parsed[2].severity == "Information", "info → Information",
          parsed[2].severity)
    # Отпечаток дополняется именем алерта: защита от одинаковых
    # fingerprint у разных алертов (Grafana так умеет)
    check(parsed[0].fingerprint == "fp1|DiskFull",
          "отпечаток с именем алерта", parsed[0].fingerprint)
    check(len(set(p.fingerprint for p in parsed)) == 3,
          "все три отпечатка разные")

    print("\n4) Статусы: проблема и решение дают один отпечаток")
    problem = parse_batch(make_batch([make_alert("DiskFull", "srv-01")]))[0]
    resolved = parse_batch(make_batch(
        [make_alert("DiskFull", "srv-01", status="resolved")], status="resolved"
    ))[0]
    check(problem.status == "PROBLEM", "статус проблемы")
    check(resolved.status == "RESOLVED", "статус решения", resolved.status)
    check(problem.fingerprint == resolved.fingerprint,
          "отпечатки совпадают — инцидент найдётся",
          f"{problem.fingerprint} != {resolved.fingerprint}")

    print("\n5) Смешанный батч: статус у каждого свой")
    mixed = make_batch([
        make_alert("A", "s1", status="firing"),
        make_alert("B", "s2", status="resolved"),
    ], status="firing")
    mixed_parsed = parse_batch(mixed)
    check(mixed_parsed[0].status == "PROBLEM", "первый — проблема")
    check(mixed_parsed[1].status == "RESOLVED",
          "второй — решение (статус элемента важнее группы)",
          mixed_parsed[1].status)

    print("\n5b) Grafana: массив алертов на верхнем уровне")
    # Grafana отправляет не объект с alerts, а просто массив
    grafana = [
        {
            "status": "firing",
            "annotations": {"summary": "Instance down"},
            "labels": {"alertname": "InstanceDown", "instance": "instance1"},
            "startsAt": "2026-12-16T11:30:00.256Z",
            "endsAt": "2026-12-16T15:30:00.256Z",
            "fingerprint": "b77d941310f9d381",
        },
        {
            "status": "firing",
            "annotations": {"summary": "CPU high"},
            "labels": {"alertname": "CpuUsage", "instance": "instance1"},
            "startsAt": "2026-12-16T11:30:00.256Z",
            "endsAt": "2026-12-16T15:30:00.256Z",
            "fingerprint": "b77d941310f9d381",
        },
    ]

    check(is_batch(grafana), "массив распознан как батч")
    g_alerts = parse_batch(grafana)
    check(len(g_alerts) == 2, "оба алерта разобраны", str(len(g_alerts)))
    check(g_alerts[0].alert_name == "InstanceDown", "имя первого")
    check(g_alerts[1].alert_name == "CpuUsage", "имя второго")

    # Одинаковый fingerprint у разных алертов не должен их склеивать
    check(g_alerts[0].fingerprint != g_alerts[1].fingerprint,
          "одинаковый fingerprint не склеивает алерты",
          f"{g_alerts[0].fingerprint} == {g_alerts[1].fingerprint}")

    # Давность и метки
    check(g_alerts[0].duration, "длительность вычислена",
          g_alerts[0].duration)
    check("ч" in g_alerts[0].duration or "мин" in g_alerts[0].duration,
          "длительность в понятном виде", g_alerts[0].duration)

    print("\n5c) Широкие метки: различают алерты и попадают в текст")
    # Реальный кейс: один alertname, разные service_name
    wide = [
        {
            "status": "firing",
            "annotations": {"summary": "Incoming proxy errors"},
            "labels": {
                "alertname": "ESB PROXY",
                "grafana_folder": "AQ Example/ESB bus",
                "instance": "esb-node-01.example.com:9201",
                "job": "esb_statsT2",
                "service_name": "example_Incoming_PROXY",
                "service_type": "proxy",
            },
            "fingerprint": "abc123",
        },
        {
            "status": "firing",
            "annotations": {"summary": "Outgoing proxy errors"},
            "labels": {
                "alertname": "ESB PROXY",
                "grafana_folder": "AQ Example/ESB bus",
                "instance": "esb-node-01.example.com:9201",
                "job": "esb_statsT2",
                "service_name": "example_Outgoing_PROXY",
                "service_type": "proxy",
            },
            "fingerprint": "abc123",
        },
    ]

    wide_parsed = parse_batch(wide)
    check(len(wide_parsed) == 2, "оба алерта разобраны", str(len(wide_parsed)))

    # Разные service_name при одинаковом alertname и fingerprint — разные инциденты
    check(wide_parsed[0].fingerprint != wide_parsed[1].fingerprint,
          "разные service_name дают разные отпечатки",
          wide_parsed[0].fingerprint)
    check("Incoming_PROXY" in wide_parsed[0].fingerprint,
          "service_name в отпечатке", wide_parsed[0].fingerprint)

    # Все метки сохраняются и выводятся
    wide_text = alert_text(wide_parsed[0])
    for key, value in wide_parsed[0].labels.items():
        if key in ("alertname", "instance"):
            continue
        check(value in wide_text, f"метка {key} в тексте", value)

    # Служебные метки не дублируются: alertname и instance уже в заголовке
    check("alertname=" not in wide_text, "alertname не дублируется в метках")
    check("instance=" not in wide_text, "instance не дублируется в метках")

    # Сводка тоже показывает ключевые метки: без них «DLQ host:8161»
    # не говорит, какой сервис шумит
    wide_summary = group_summary(wide_parsed, channel="esb")
    check("service_name=example_Incoming_PROXY" in wide_summary,
          "service_name в сводке", wide_summary[:150])
    check("service_type=proxy" in wide_summary,
          "service_type в сводке")
    check("(" in wide_summary and ")" in wide_summary,
          "метки в скобках")

    # Длинные организационные метки не попадают в сводку
    check("grafana_folder=" not in wide_summary,
          "grafana_folder не засоряет сводку")
    check("AQ Aquarius System" not in wide_summary,
          "путь к папке Grafana не выводится")

    # Смена severity не меняет отпечаток: инцидент должен находиться
    sev_warn = parse_batch([{
        "status": "firing", "fingerprint": "f1",
        "labels": {"alertname": "X", "instance": "s", "severity": "warning"},
    }])[0]
    sev_crit = parse_batch([{
        "status": "firing", "fingerprint": "f1",
        "labels": {"alertname": "X", "instance": "s", "severity": "critical"},
    }])[0]
    check(sev_warn.fingerprint == sev_crit.fingerprint,
          "смена severity не меняет отпечаток",
          f"{sev_warn.fingerprint} vs {sev_crit.fingerprint}")

    print("\n5d) Дополнительные данные в сообщении")
    rich = PromAlert(
        status="PROBLEM", severity="High",
        alert_name="DiskFull", instance="srv-01",
        summary="Диск заполнен",
        starts_at="2026-12-16T11:30:00Z",
        ends_at="0001-01-01T00:00:00Z",
        labels={"alertname": "DiskFull", "instance": "srv-01", "job": "node"},
    )
    rich_text = alert_text(rich)
    check("Длится:" in rich_text, "показана давность", rich_text[:80])
    check("Метки:" in rich_text, "показаны прочие метки")
    check("job=node" in rich_text, "метка job в тексте")
    check("alertname=" not in rich_text,
          "служебные метки не дублируются")

    print("\n6) Статус группы, если у элемента нет своего")
    no_status = make_batch([{
        "labels": {"alertname": "X", "instance": "s1"},
        "annotations": {"summary": "текст"},
    }], status="resolved")
    check(parse_batch(no_status)[0].status == "RESOLVED",
          "взят статус группы")

    print("\n7) Отпечаток без alertname")
    only_instance = make_batch([{
        "labels": {"instance": "srv-x"},
        "annotations": {"summary": "тест"},
    }])
    check(parse_batch(only_instance)[0].fingerprint == "instance=srv-x",
          "отпечаток из instance",
          parse_batch(only_instance)[0].fingerprint)

    print("\n8) Текст отдельного сообщения")
    single = parse_batch(make_batch([
        make_alert("DiskFull", "srv-01", severity="critical", summary="Диск заполнен")
    ]))[0]
    text = alert_text(single)
    check("Проблема" in text, "метка проблемы", text[:40])
    check("DiskFull srv-01" in text, "заголовок в тексте")
    check("Диск заполнен" in text, "описание в тексте")
    check("Строгость: High" in text, "строгость в тексте")

    # Заголовок, описание и строгость — на разных строках
    parts = text.split("<br>")
    check(len(parts) >= 3, "минимум три строки",
          str(len(parts)))
    check("Проблема" in parts[0], "первая строка — заголовок")
    check("Диск заполнен" in parts[1], "вторая строка — описание")
    check(any("Строгость" in p for p in parts), "строгость есть в тексте")
    check("\n" not in text, "символа \n нет (TrueConf его не рисует)")

    resolved_alert = parse_batch(make_batch([
        make_alert("X", "s1", status="resolved")
    ], status="resolved"))[0]
    check("Решено" in alert_text(resolved_alert), "метка решения")

    print("\n9) Сводка")
    summary = group_summary(parsed, limit=4000)
    check("проблем: 3" in summary, "счётчик проблем",
          summary.split("<br>")[0])
    check("Сводка алертов" in summary, "заголовок по умолчанию",
          summary.split("<br>")[0])

    # Заголовок с именем канала: «Сводка <канал>» — видно, откуда пришёл батч
    for chan in ("ai", "linux_infra", "zabbix"):
        titled = group_summary(parsed, limit=4000, channel=chan)
        head = titled.split("<br>")[0]
        check(f"Сводка {chan}" in head,
              f"заголовок содержит канал: {chan}", head)

    # Пустое имя канала — общий заголовок
    plain = group_summary(parsed, limit=4000, channel="")
    check("Сводка алертов" in plain.split("<br>")[0],
          "без канала — заголовок по умолчанию",
          plain.split("<br>")[0])
    check("High" in summary, "строгость видна")
    check("DiskFull srv-01" in summary, "алерт в сводке")

    # TrueConf рисует перенос только через <br>: символ \n невидим,
    # и без этого все алерты слипаются в одну строку
    check("<br>" in summary, "переносы строк через <br> (иначе всё слипнется)")
    check("\n" not in summary, "символа \n в сводке нет")
    check(len(summary.split("<br>")) >= 4,
          "каждый алерт на своей строке",
          str(len(summary.split("<br>"))))

    # Ровно одна иконка на строку: статус важнее строгости.
    # Было «🔴 🔴 High: …» — три значка подряд мешали читать.
    import re as _re

    row_lines = [ln for ln in summary.split("<br>")
                 if ln.startswith("❌") or ln.startswith("✅")]
    check(row_lines, "строки алертов найдены", str(len(row_lines)))

    for line in row_lines:
        icons = _re.findall(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", line)
        check(len(icons) == 1,
              "одна иконка в строке алерта", f"{line[:40]} -> {icons}")
        check(line.startswith("❌") or line.startswith("✅"),
              "строка начинается со статуса", line[:20])

    check("🔴" not in summary, "иконок проблемы нет")
    check("🟡" not in summary, "иконок строгости нет")
    check("🟠" not in summary, "иконок среднего уровня нет")

    print("\n9a) Ссылки и оформление")
    # Ссылки оборачиваются в <a href>: в клиенте TrueConf они кликабельны,
    # и длинный URL не занимает полстроки
    linked = parse_batch([{
        "status": "firing",
        "labels": {"alertname": "ESB", "instance": "srv:9201"},
        "annotations": {
            "summary": "ошибки",
            "runbook_url": "https://grafana.local/runbook?x=1&y=2",
        },
        "generatorURL": "https://grafana.local/source",
        "fingerprint": "lk1",
    }])[0]

    linked_text = alert_text(linked)
    check('<a href="https://grafana.local/source">Source</a>' in linked_text,
          "Source — ссылка с коротким текстом", linked_text[:100])
    check('>Runbook</a>' in linked_text, "Runbook — ссылка")
    check("&amp;" in linked_text,
          "амперсанд в URL экранирован (иначе сервер выбросит тег)")

    # Все ссылки — в одной строке, а не каждая на своей
    lines_with_links = [ln for ln in linked_text.split("<br>") if "<a href=" in ln]
    check(len(lines_with_links) == 1,
          "все ссылки в одной строке", str(len(lines_with_links)))
    check(" · " in lines_with_links[0],
          "ссылки разделены точкой", lines_with_links[0][:80])

    # Silence из аннотаций
    with_silence = parse_batch([{
        "status": "firing",
        "labels": {"alertname": "S", "instance": "x"},
        "annotations": {"silence_url": "https://grafana.local/silence"},
        "generatorURL": "https://grafana.local/src",
        "fingerprint": "sl1",
    }])[0]
    silence_text = alert_text(with_silence)
    check(">Silence</a>" in silence_text, "Silence — ссылка",
          silence_text[:100])
    check(silence_text.count("<a href=") == 2,
          "две ссылки в строке", str(silence_text.count("<a href=")))

    # Все четыре ссылки вместе: generatorURL, runbook, silence, externalURL
    all_payload = {
        "status": "firing", "version": "4",
        "externalURL": "http://alertmanager.local:9093",
        "alerts": [{
            "status": "firing",
            "labels": {"alertname": "A", "instance": "x"},
            "annotations": {
                "runbook_url": "https://grafana.local/rb",
                "silence_url": "https://grafana.local/si",
            },
            "generatorURL": "https://grafana.local/src",
            "fingerprint": "al1",
        }],
    }
    all_links = parse_batch(all_payload)[0]
    check(len(all_links.links) == 4, "четыре ссылки", str(len(all_links.links)))
    labels_in_links = [label for label, _ in all_links.links]
    check(labels_in_links == ["Source", "Runbook", "Silence", "External"],
          "порядок ссылок", str(labels_in_links))

    all_text = alert_text(all_links)
    check(all_text.count("<a href=") == 4,
          "все четыре в одной строке", str(all_text.count("<a href=")))

    # externalURL приходит на уровне группы, а не алерта
    check(all_links.external_url == "http://alertmanager.local:9093",
          "externalURL из обёртки", all_links.external_url)

    # Совпадающие адреса не дублируются
    dup = parse_batch({
        "status": "firing", "version": "4",
        "externalURL": "https://grafana.local/same",
        "alerts": [{
            "status": "firing",
            "labels": {"alertname": "D", "instance": "x"},
            "generatorURL": "https://grafana.local/same",
            "fingerprint": "dd1",
        }],
    })[0]
    check(len(dup.links) == 1,
          "одинаковые адреса не дублируются", str(len(dup.links)))
    check(dup.links[0][0] == "Source",
          "остался Source", str(dup.links))

    # Только externalURL — без generatorURL
    only_ext = parse_batch({
        "status": "firing", "version": "4",
        "externalURL": "http://am.local:9093",
        "alerts": [{
            "status": "firing",
            "labels": {"alertname": "E", "instance": "x"},
            "fingerprint": "ee1",
        }],
    })[0]
    check(len(only_ext.links) == 1 and only_ext.links[0][0] == "External",
          "External без Source", str(only_ext.links))

    # Жирный только на имени алерта, не на всей строке
    check("<b>ESB srv:9201</b>" in linked_text,
          "жирный на имени алерта", linked_text[:80])
    check("<b>❌" not in linked_text,
          "метка статуса не жирная")

    # В сводке тоже ссылка, а не голый URL
    linked_summary = group_summary([linked], channel="default")
    check('<a href="https://grafana.local/source">Source</a>' in linked_summary,
          "в сводке Source — ссылка")
    # URL только внутри href, отдельной строкой его нет
    check(linked_summary.count("https://grafana.local/source") == 1,
          "URL встречается один раз (в href)",
          str(linked_summary.count("https://grafana.local/source")))

    print("\n9b) Только решения — сводка не отправляется")
    # При восстановлении сводка «✅ Решено …» дублирует работу режима
    # канала. Grafana с «Disable resolved message» вообще не присылает
    # resolved, но другие источники присылают.
    only_res = parse_batch([
        make_alert("A", "s1", status="resolved"),
        make_alert("B", "s2", status="resolved"),
    ] and make_batch([
        make_alert("A", "s1", status="resolved"),
        make_alert("B", "s2", status="resolved"),
    ], status="resolved"))

    check(len(only_res) == 2, "два решения разобраны", str(len(only_res)))
    check(all(a.status == "RESOLVED" for a in only_res),
          "все алерты — решения")

    # Формат сводки: без пустой строки после заголовка
    plain_sum = group_summary(parsed, channel="esb")
    check("<br><br>" not in plain_sum,
          "нет пустой строки после заголовка", plain_sum[:60])
    check(plain_sum.count("<br>") == len(plain_sum.split("<br>")) - 1,
          "разделители корректны")

    print("\n10) Обрезка длинной сводки")
    many = [
        type("A", (), {
            "status": "PROBLEM", "severity": "High",
            "alert_name": f"ОченьДлинноеИмя-{i:03d}",
            "instance": f"хост-{i:03d}.example.internal",
            "icon": "🔴", "title": f"ОченьДлинноеИмя-{i:03d} хост-{i:03d}",
        })()
        for i in range(150)
    ]
    long_summary = group_summary(many, limit=4000)
    check(len(long_summary) <= 4000, "не превышает лимит", str(len(long_summary)))
    check("и ещё" in long_summary, "указано, сколько скрыто",
          long_summary.splitlines()[-1])

    print("\n11) HTTP: /v2/webhook")
    import bot_multy as app
    from aiohttp.test_utils import TestClient, TestServer

    await app.init_runtime_for_tests()
    app._delivered_recent = {}
    app._delivered_dirty = False
    app.state_manager.settings["incident_mode"] = "notify"
    await app.state_manager.add_channel("pb", "chat-pb", created_by="t")

    await app.runner.start()
    await app.runner.wait_ready(timeout=5)
    client = TestClient(TestServer(await app.build_web_app()))
    await client.start_server()
    try:
        app.bot.sent.clear()

        resp = await client.post("/v2/webhook?channel=pb", json=REAL_PAYLOAD)
        check(resp.status == 200, "реальный payload принят", str(resp.status))
        data = await resp.json()
        check(data.get("alerts") == 1, "один алерт", str(data.get("alerts")))
        check(data.get("posted") == 1, "сводка отправлена", str(data.get("posted")))

        app.bot.sent.clear()
        resp = await client.post("/v2/webhook?channel=pb", json=multi)
        data = await resp.json()
        check(data.get("alerts") == 3, "три алерта", str(data.get("alerts")))
        check(len(app.bot.sent) == 1,
              "режим notify — только сводка одним сообщением",
              str(len(app.bot.sent)))

        resp = await client.post("/v2/webhook?channel=pb", json={"status": "firing"})
        check(resp.status == 400, "без alerts — 400", str(resp.status))

        # PowerShell и Windows-редакторы пишут UTF-8 с BOM: такой файл
        # отправляют через curl -d @file, и запрос не должен падать
        import json as _json

        bom_body = b"\xef\xbb\xbf" + _json.dumps(multi).encode("utf-8")
        resp = await client.post(
            "/v2/webhook?channel=pb", data=bom_body,
            headers={"Content-Type": "application/json"},
        )
        check(resp.status == 200, "тело с BOM принимается", str(resp.status))
        data = await resp.json()
        check(data.get("alerts") == 3, "BOM не мешает разбору",
              str(data.get("alerts")))

        resp = await client.post("/v2/webhook?channel=nosuch", json=REAL_PAYLOAD)
        check(resp.status == 404, "неизвестный канал — 404", str(resp.status))

        print("\n12) Старый /webhook не изменился")
        app.bot.sent.clear()
        resp = await client.post(
            "/webhook?channel=pb", json={"message": "❌ Проблема X\nY"}
        )
        check(resp.status == 200, "старый эндпоинт работает", str(resp.status))
        check(len(app.bot.sent) == 1, "отправлено одно сообщение")
        check("X" in app.bot.sent[0]["text"], "текст передан как есть")

        print("\n12b) Вид вывода: сводка, поштучно, оба")
        # Вид вывода батча — отдельная настройка канала, не связанная
        # с режимом восстановления. Иначе канал «удалить» получал только
        # отдельные сообщения, и группировка Prometheus теряла смысл.
        output_cases = [
            ("summary", 1, "summary: одна сводка"),
            ("each", 3, "each: поштучно"),
            ("both", 4, "both: сводка и поштучно"),
        ]

        for out_mode, want_sent, label in output_cases:
            await app.state_manager.set_channel_batch_mode("pb", out_mode)
            await app.state_manager.set_channel_incident_mode("pb", "notify")
            app.bot.sent.clear()
            # Сбрасываем реестр доставленного: одинаковый батч во второй раз
            # будет отброшен защитой от дублей, и сообщений не появится.
            app._delivered_recent = {}
            try:
                app.bot.removed.clear()
            except Exception:
                pass

            resp = await client.post("/v2/webhook?channel=pb", json=multi)
            data = await resp.json()
            check(data.get("posted") == want_sent, label,
                  f"posted={data.get('posted')}")
            check(len(app.bot.sent) == want_sent,
                  f"{out_mode}: сообщений в чате {want_sent}",
                  str(len(app.bot.sent)))

        # Вид вывода не зависит от режима восстановления
        await app.state_manager.set_channel_batch_mode("pb", "summary")
        await app.state_manager.set_channel_incident_mode("pb", "delete")
        app.state_manager.settings["delete_messages_enabled"] = True
        app.bot.sent.clear()
        app._delivered_recent = {}
        resp = await client.post("/v2/webhook?channel=pb", json=multi)
        data = await resp.json()
        check(data.get("posted") == 1,
              "batch_mode=summary работает и при режиме delete",
              f"posted={data.get('posted')}")
        check(data.get("mode") == "delete", "режим удаления сохранён",
              str(data.get("mode")))

        await app.state_manager.set_channel_batch_mode("pb", None)
        check(app.state_manager.effective_batch_mode("pb") ==
              app.state_manager.global_batch_mode(),
              "сброс настроек канала возвращает глобальную")

        print("\n13) Режим delete с выводом поштучно")
        # Для удаления сообщений нужен batch_mode=each: сообщение на алерт
        # привязывается к отпечатку и удаляется при решении.
        await app.state_manager.set_channel_batch_mode("pb", "each")
        await app.state_manager.set_channel_incident_mode("pb", "delete")
        app.state_manager.settings["delete_messages_enabled"] = True
        app.bot.sent.clear()
        app._delivered_recent = {}
        # Чистим историю инцидентов: прошлые блоки с теми же отпечатками
        # оставили записи, и при решении удалялись бы и их сообщения тоже.
        app.state_manager.raw["error_history"] = {}
        try:
            app.bot.removed.clear()
        except Exception:
            pass

        resp = await client.post("/v2/webhook?channel=pb", json=multi)
        data = await resp.json()
        check(data.get("mode") == "delete", "режим delete", str(data.get("mode")))
        check(data.get("posted") == 3,
              "три отдельных сообщения", str(data.get("posted")))
        check(len(app.bot.sent) == 3, "в чате три сообщения",
              str(len(app.bot.sent)))

        resolved_multi = make_batch([
            make_alert("DiskFull", "srv-01", status="resolved",
                       severity="critical", fingerprint="fp1"),
            make_alert("HighCPU", "srv-02", status="resolved",
                       severity="warning", fingerprint="fp2"),
            make_alert("MemLow", "srv-03", status="resolved",
                       severity="info", fingerprint="fp3"),
        ], status="resolved")

        # Считаем прирост удалений: накопились от прошлых блоков
        removed_before = len(getattr(app.bot, "removed", []))
        before = len(app.bot.sent)
        app._delivered_recent = {}
        resp = await client.post("/v2/webhook?channel=pb", json=resolved_multi)
        data = await resp.json()
        check(data.get("skipped") == 3,
              "решения обработаны без отправки", str(data.get("skipped")))
        check(len(app.bot.sent) == before,
              "новых сообщений нет", str(len(app.bot.sent) - before))
        removed = len(getattr(app.bot, "removed", [])) - removed_before
        check(removed == 3, "удалено три сообщения", str(removed))
    finally:
        await client.close()
        await app.runner.stop()

    cleanup()
    print()
    if FAILED:
        print(f"❌ Провалено: {len(FAILED)}")
        for item in FAILED:
            print(f"   • {item}")
        return 1
    print("✅ Проверки пройдены")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
