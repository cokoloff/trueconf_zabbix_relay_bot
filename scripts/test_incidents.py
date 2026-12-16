#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Проверка режимов реакции на восстановление инцидента."""

import asyncio
import os
import shutil
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
os.chdir(PROJECT_ROOT)

os.environ["LOG_DIR"] = "logs_inc"
os.environ["STATE_FILE"] = "bs_inc.json"
os.environ["OUTBOX_FILE"] = "ob_inc.json"
os.environ["DELIVERED_FILE"] = "dl_inc.json"
os.environ["LOCAL_ADMIN_PASSWORD_FILE"] = "la_inc.txt"
os.environ["ADMIN_MODE"] = "strict"
os.environ["ADMIN_IDS"] = "admin@example.com"
os.environ.setdefault("WEBUI_AUTH", "none")

FAILED = []


def check(cond: bool, title: str, detail: str = "") -> None:
    print(("  ✅ " if cond else "  ❌ ") + title + ("" if cond else f" {detail}"))
    if not cond:
        FAILED.append(title)


def cleanup():
    for name in ("logs_inc", "bs_inc.json", "ob_inc.json", "dl_inc.json", "la_inc.txt"):
        p = Path(name)
        if p.is_file():
            p.unlink()
        elif p.is_dir():
            shutil.rmtree(p, ignore_errors=True)


async def main() -> int:
    print("1) Ключ инцидента совпадает у PROBLEM и RESOLVED")
    from test_smoke import install_stub_sdk

    install_stub_sdk()
    import bot_multy as app

    pairs = [
        ("по triggerid",
         {"subject": "❌ Проблема GRE", "triggerid": "12345"},
         {"subject": "✅ Решено GRE", "triggerid": "12345"}),
        ("по имени триггера",
         {"subject": "❌ Проблема GRE-R201", "message": "a"},
         {"subject": "✅ Решено GRE-R201", "message": "b"}),
        ("по тексту без меток",
         {"message": "❌ Проблема Zabbix\nSelf check failed"},
         {"message": "✅ Решено Zabbix\nSelf check failed"}),
    ]
    for label, problem, resolved in pairs:
        k1 = app.parse_alert(problem, "net")["incident_key"]
        k2 = app.parse_alert(resolved, "net")["incident_key"]
        check(k1 == k2, f"ключи совпадают {label}", f"{k1} != {k2}")

    # Разные инциденты дают разные ключи
    a = app.parse_alert({"subject": "❌ Проблема A"}, "net")["incident_key"]
    b = app.parse_alert({"subject": "❌ Проблема B"}, "net")["incident_key"]
    check(a != b, "разные триггеры — разные ключи")

    print("\n1b) Иконки не ломают ключ инцидента")
    icon_pairs = [
        ("📢 ❌ Проблема GRE-R201-FW-FI", "📢 ✅ Решено GRE-R201-FW-FI"),
        ("🌐 ❌ Проблема GRE-R201 172.24.199.21",
         "🌐 ✅ Решено GRE-R201 172.24.199.21"),
        ("📌 ❌ Проблема Disk", "📌 ✅ Решено Disk"),
        ("📈 ❌ Проблема Zabbix", "📈 ✅ Решено Zabbix"),
        ("📢 🌐 ❌ Проблема X", "📢 🌐 ✅ Решено X"),
    ]
    for problem_icon, resolved_icon in icon_pairs:
        k_p = app.parse_alert({"message": problem_icon}, "net")["incident_key"]
        k_r = app.parse_alert({"message": resolved_icon}, "net")["incident_key"]
        check(k_p == k_r, f"ключи совпадают: {problem_icon[:28]}",
              f"{k_p} != {k_r}")

    print("\n1c) Изменчивые данные не ломают ключ")
    # Реальный текст Zabbix: время в «Оперативные данные» меняется при
    # каждом повторном уведомлении
    def zabbix_message(timestamp: str, marker: str = "❌ Проблема") -> str:
        return (
            f"📢 {marker} srv-bckp01.example.com 10.0.0.44\n"
            "Windows: System time is out of sync (diff with Zabbix server > 10s)\n"
            "Строгость: Warning ⚠\n"
            f"Оперативные данные: {timestamp}"
        )

    times = ["2026.11.18 04:02:49", "2026.11.18 05:33:10", "2026.11.18 06:15:22"]
    time_keys = [
        app.parse_alert({"message": zabbix_message(t)}, "li")["incident_key"]
        for t in times
    ]
    check(len(set(time_keys)) == 1,
          "разное время в «Оперативные данные» даёт один ключ",
          str(time_keys))

    # PROBLEM и RESOLVED с разным временем — тоже один ключ
    k_prob = app.parse_alert(
        {"message": zabbix_message("2026.11.18 04:02:49")}, "li"
    )["incident_key"]
    k_res = app.parse_alert(
        {"message": zabbix_message("2026.11.18 04:30:00", "✅ Решено")}, "li"
    )["incident_key"]
    check(k_prob == k_res,
          "проблема и решение с разным временем совпадают",
          f"{k_prob} != {k_res}")

    # В ключ идёт только первая строка
    check(
        app._strip_status_marks(
            zabbix_message("2026.11.18 04:02:49").splitlines()[0]
        ) == "srv-bckp01.example.com 10.0.0.44",
        "в ключ идёт только имя хоста из первой строки",
    )

    print("\n1d) Реальные форматы Zabbix: две строки в ключе")
    real_cases = [
        (
            "passwd",
            "📢 ❌ Проблема srv-pg02.example.com 10.1.2.34\n"
            "Файл passwd на srv-pg02.example.com был изменен\n"
            "Строгость: Average ⚡\nОперативные данные: 8bfb6e60",
            "📢 ✅ Решено srv-pg02.example.com 10.1.2.34\n"
            "Файл passwd на srv-pg02.example.com был изменен\n"
            "Решена через 1h 0m 0s в 17:01:33  2026.11.13\n"
            "Строгость: Average ⚡\nОперативные данные: 8bfb6e60",
        ),
        (
            "счётчик сессий",
            "🌐 ❌ Проблема FW-UG1000-1 10.3.4.5\nUDP_session_count_over 30000\n"
            "Строгость: Average ⚡\nОперативные данные: 76304",
            "🌐 ✅ Решено FW-UG1000-1 10.3.4.5 \nUDP_session_count_over 30000\n"
            "Решена через 1m 0s в 19:35:23  2026.11.17\n"
            "Строгость: Average ⚡\nОперативные данные: 68586858",
        ),
        (
            "расхождение времени",
            "📢 ❌ Проблема srv-bckp01 10.0.0.44\n"
            "Windows: System time is out of sync\n"
            "Строгость: Warning ⚠\nОперативные данные: 2026.11.18 04:02:49",
            "📢 ✅ Решено srv-bckp01 10.0.0.44\n"
            "Windows: System time is out of sync\n"
            "Строгость: Warning ⚠\nОперативные данные: 2026.11.18 05:33:10",
        ),
        (
            "услуга (разные тексты)",
            '📢 Проблема с услугой "1C WMS": Status changed to High\n'
            "Время возникновения: 18:12:19 2026.11.11\n"
            'Проблема: Status of service "1C WMS" changed to High\n'
            "Услуга: 1C WMS",
            '📢 ✅ Услуга "1C WMS" восстановлена\n'
            "Проблема решена через 30s\n"
            "Время восстановления: 18:12:49 2026.11.11\n"
            'Проблема: Status of service "1C WMS" changed to High\n'
            "Длительность: 30s",
        ),
    ]

    for label, problem_text, resolved_text in real_cases:
        k_p = app.parse_alert({"message": problem_text}, "ch")["incident_key"]
        k_r = app.parse_alert({"message": resolved_text}, "ch")["incident_key"]
        check(k_p == k_r, f"ключи совпадают: {label}", f"{k_p} != {k_r}")

    # Разные инциденты не должны склеиваться
    a_key = app.parse_alert(
        {"message": "❌ Проблема srv-A\nДиск заполнен"}, "ch"
    )["incident_key"]
    b_key = app.parse_alert(
        {"message": "❌ Проблема srv-B\nДиск заполнен"}, "ch"
    )["incident_key"]
    c_key = app.parse_alert(
        {"message": "❌ Проблема srv-A\nCPU высокий"}, "ch"
    )["incident_key"]
    check(a_key != b_key, "разные хосты — разные ключи")
    check(a_key != c_key, "разные проблемы — разные ключи")

    # В ключ не попадают изменчивые строки
    key_text = app._incident_text_key(real_cases[0][1], 2)
    check("\u0421\u0442\u0440\u043e\u0433\u043e\u0441\u0442\u044c" not in key_text,
          "строгость не входит в ключ", key_text[:60])
    check("04:02:49" not in app._incident_text_key(real_cases[2][1], 2),
          "время не входит в ключ")

    print("\n1e) Иконки: снимаются любые, метки статуса не путаются")
    # Все иконки, которые ставит бот — должны сниматься
    bot_icons = set()
    for ch_name in ("default", "critical", "warning", "info", "database",
                    "network", "1c", "cpu", "memory", "disk", "security",
                    "app", "monitoring", "alerts", "zabbix", "service", "sla"):
        bot_icons.add(app.get_channel_icon(ch_name))

    not_stripped = []
    for icon_char in bot_icons:
        cleaned = app._strip_status_marks(f"{icon_char} ❌ Проблема X")
        if cleaned != "X":
            not_stripped.append((icon_char, cleaned))
    check(not not_stripped,
          f"все иконки бота снимаются ({len(bot_icons)} шт)",
          str(not_stripped))

    # Метки статуса НЕ считаются иконкой канала
    for status_text in ("❌ Проблема A", "✅ Решено A", "🔥 Проблема B"):
        check(not app._starts_with_channel_icon(status_text),
              f"метка статуса не блокирует иконку: {status_text[:18]}")

    # Настоящие иконки канала определяются
    for icon_char in ("📢", "🌐", "ℹ️", "🗄️", "🚨"):
        check(app._starts_with_channel_icon(f"{icon_char} текст"),
              f"иконка канала распознана: {icon_char}")

    # Обычный текст — не иконка
    check(not app._starts_with_channel_icon("Обычный текст"),
          "обычный текст не считается иконкой")

    # Числа и технические строки очистка не трогает
    for plain in ("2026.11.18 04:02:49", "UDP over 30000", "srv-01 10.0.0.1"):
        check(app._strip_status_marks(plain) == plain,
              f"текст не искажён: {plain[:20]}")

    # Слово «Проблема» в начале — это метка статуса, она снимается
    check(app._strip_status_marks("Проблема GRE-R201") == "GRE-R201",
          "метка «Проблема» снимается",
          app._strip_status_marks("Проблема GRE-R201"))

    print("\n1f) Универсальное правило: любое оформление до текста")
    symbol_variants = [
        ("📢 ❌ Проблема X", "X"),
        ("🌐 ❌ Проблема X", "X"),
        ("ℹ️ ❌ Проблема X", "X"),
        ("🗄️ ❌ Проблема X", "X"),
        ("★☆ ❌ Проблема X", "X"),
        ("►❖▲ ❌ Проблема X", "X"),
        ("【❌】Проблема X", "X"),
        ("...❌ Проблема X", "X"),
        ("- - - ❌ Проблема X", "X"),
        ("🔥 💀 ⚡ ❌ Проблема X", "X"),
        ("❌ Проблема X", "X"),
    ]
    for source, expected in symbol_variants:
        got = app._strip_status_marks(source)
        check(got == expected,
              f"оформление снято: {source[:24]}", repr(got))

    # Буквоподобные пиктограммы тоже считаются оформлением
    for letterlike in ("ℹ", "™", "№"):
        check(not app._is_text_char(letterlike),
              f"буквоподобная пиктограмма не текст: {letterlike}")

    # Настоящие буквы и цифры — это текст
    for text_char in ("П", "A", "5", "я"):
        check(app._is_text_char(text_char),
              f"буква/цифра считается текстом: {text_char}")


    print("\n1g) Канал входит в ключ инцидента")
    same_text = (
        "📢 ❌ Проблема Zabbix server 127.0.0.1\n"
        "Utilization of preprocessing manager processes over 75%\n"
        "Строгость: Average ⚡\nОперативные данные: 90.05 %"
    )
    same_resolved = same_text.replace("❌ Проблема", "✅ Решено").replace(
        "90.05", "91.2"
    )

    # Один триггер в разных каналах — разные инциденты
    k_linux = app.parse_alert({"message": same_text}, "linux_infra")["incident_key"]
    k_zabbix = app.parse_alert({"message": same_text}, "zabbix")["incident_key"]
    check(k_linux != k_zabbix,
          "разные каналы — разные ключи", f"{k_linux} == {k_zabbix}")

    # Внутри канала проблема и решение совпадают
    for ch_name in ("linux_infra", "zabbix"):
        k_p = app.parse_alert({"message": same_text}, ch_name)["incident_key"]
        k_r = app.parse_alert({"message": same_resolved}, ch_name)["incident_key"]
        check(k_p == k_r,
              f"в канале {ch_name} проблема и решение совпадают",
              f"{k_p} != {k_r}")

    # Разные процессы — разные инциденты
    lld_text = same_text.replace("preprocessing manager", "LLD manager")
    k_lld = app.parse_alert({"message": lld_text}, "linux_infra")["incident_key"]
    check(k_lld != k_linux, "разные процессы — разные ключи")

    print("\n2) Очистка меток статуса")
    check(app._strip_status_marks("❌ Проблема GRE-R201") == "GRE-R201",
          "❌ Проблема убрано",
          app._strip_status_marks("❌ Проблема GRE-R201"))
    check(app._strip_status_marks("✅ Решено GRE-R201") == "GRE-R201",
          "✅ Решено убрано",
          app._strip_status_marks("✅ Решено GRE-R201"))
    check(app._strip_status_marks("Обычный текст") == "Обычный текст",
          "текст без меток не меняется")

    print("\n3) Режимы реакции")
    for mode in ("notify", "delete", "resolve", "both"):
        await app.init_runtime_for_tests()
        app._delivered_recent = {}
        app._delivered_dirty = False
        app.state_manager.settings["incident_mode"] = mode
        app.state_manager.settings["delete_messages_enabled"] = True
        app.state_manager.settings["error_delete_threshold_hours"] = 999
        app.state_manager.raw["error_history"] = {}

        try:
            app.bot.sent.clear()
        except Exception:
            pass

        await app.runner.start()
        await app.runner.wait_ready(timeout=5)

        k1 = app.parse_alert({"subject": "❌ Проблема Тест", "message": "x"}, "net")["incident_key"]
        k2 = app.parse_alert({"subject": "✅ Решено Тест", "message": "x"}, "net")["incident_key"]

        await app._track_incident(
            {"status": "PROBLEM", "incident_key": k1,
             "subject": "❌ Проблема Тест", "message": "x"},
            "chat-1", "net", "msg-123",
        )
        stored = app.state_manager.get_error(k1)
        check(stored is not None, f"[{mode}] проблема записана в историю")
        check(stored and stored.get("message_id") == "msg-123",
              f"[{mode}] message_id сохранён",
              str(stored.get("message_id") if stored else None))

        before = len(app.bot.sent)
        await app._track_incident(
            {"status": "RESOLVED", "incident_key": k2,
             "subject": "✅ Решено Тест", "message": "x"},
            "chat-1", "net", None,
        )
        added = len(app.bot.sent) - before

        if mode == "notify":
            check(added == 0, "[notify] сообщение не отправляется", str(added))
        elif mode == "delete":
            check(added == 0, "[delete] сообщение не отправляется", str(added))
        elif mode == "resolve":
            check(added == 1, "[resolve] отправлено «восстановлено»", str(added))
        else:
            check(added == 1, "[both] отправлено «восстановлено»", str(added))

        check(app.state_manager.get_error(k1) is None,
              f"[{mode}] инцидент убран из истории")

        await app.runner.stop()

    print("\n3b) Режим для отдельного канала")
    await app.init_runtime_for_tests()
    app._delivered_recent = {}
    app._delivered_dirty = False
    app.state_manager.raw["error_history"] = {}
    app.state_manager.settings["incident_mode"] = "notify"
    app.state_manager.settings["delete_messages_enabled"] = True
    app.state_manager.settings["error_delete_threshold_hours"] = 999

    await app.state_manager.add_channel("own", "chat-own", created_by="t")
    await app.state_manager.add_channel("inherits", "chat-inh", created_by="t")

    # Каналу own задаём свой режим
    await app.state_manager.set_channel_incident_mode("own", "resolve")
    check(app.state_manager.channel_incident_mode("own") == "resolve",
          "своя настройка канала сохранена")
    check(app.state_manager.channel_incident_mode("inherits") is None,
          "без своей настройки — None (наследует)")

    check(app.state_manager.channel_incident_mode("ghost") is None,
          "несуществующий канал — None")

    # Сброс на наследование
    await app.state_manager.set_channel_incident_mode("own", None)
    check(app.state_manager.channel_incident_mode("own") is None,
          "настройка канала сброшена на наследование")

    await app.state_manager.set_channel_incident_mode("own", "both")
    check(app.state_manager.channel_incident_mode("own") == "both",
          "режим both применён к каналу")

    # Фактическое поведение: свой режим важнее глобального
    await app.runner.start()
    await app.runner.wait_ready(timeout=5)
    try:
        app.bot.sent.clear()
        k1 = app.parse_alert({"subject": "❌ Проблема own", "message": "x"}, "own")["incident_key"]
        k2 = app.parse_alert({"subject": "✅ Решено own", "message": "x"}, "own")["incident_key"]
        await app._track_incident(
            {"status": "PROBLEM", "incident_key": k1,
             "subject": "❌ Проблема own", "message": "x"},
            "chat-own", "own", "msg-own",
        )
        before = len(app.bot.sent)
        await app._track_incident(
            {"status": "RESOLVED", "incident_key": k2,
             "subject": "✅ Решено own", "message": "x"},
            "chat-own", "own", None,
        )
        added = len(app.bot.sent) - before
        check(added == 1, "свой режим канала (both) важнее глобального", str(added))

        # Канал без своей настройки — работает глобальный notify
        app.bot.sent.clear()
        g1 = app.parse_alert({"subject": "❌ Проблема inh", "message": "y"}, "inherits")["incident_key"]
        g2 = app.parse_alert({"subject": "✅ Решено inh", "message": "y"}, "inherits")["incident_key"]
        await app._track_incident(
            {"status": "PROBLEM", "incident_key": g1,
             "subject": "❌ Проблема inh", "message": "y"},
            "chat-inh", "inherits", "msg-inh",
        )
        before = len(app.bot.sent)
        await app._track_incident(
            {"status": "RESOLVED", "incident_key": g2,
             "subject": "✅ Решено inh", "message": "y"},
            "chat-inh", "inherits", None,
        )
        added = len(app.bot.sent) - before
        check(added == 0, "канал без своей настройки наследует глобальную", str(added))
    finally:
        await app.runner.stop()

    print("\n3c) Повторные PROBLEM не теряются")
    await app.init_runtime_for_tests()
    app._delivered_recent = {}
    app._delivered_dirty = False
    app.state_manager.raw["error_history"] = {}
    app.state_manager.settings["incident_mode"] = "notify"

    key_rep = "repeatkey"
    # Zabbix повторяет одну и ту же проблему несколько раз
    for i in range(4):
        await app.state_manager.remember_error(
            key_rep, f"msg-{i + 1}", "linux_infra"
        )

    record_rep = app.state_manager.get_error(key_rep)
    check(record_rep is not None, "инцидент записан")
    ids_rep = record_rep.get("message_ids", [])
    check(len(ids_rep) == 4, "сохранены все 4 message_id", str(ids_rep))
    check(record_rep.get("repeat_count") == 4, "счётчик повторов: 4",
          str(record_rep.get("repeat_count")))
    check(record_rep.get("message_id") == "msg-4",
          "последний id тоже сохранён", str(record_rep.get("message_id")))

    # Повтор с уже известным id не создаёт дубликат
    await app.state_manager.remember_error(key_rep, "msg-4", "linux_infra")
    record_rep2 = app.state_manager.get_error(key_rep)
    check(len(record_rep2.get("message_ids", [])) == 4,
          "дубликат id не добавляется",
          str(record_rep2.get("message_ids")))

    # Удаление всех накопленных сообщений
    app.state_manager.raw["error_history"] = {}
    await app.state_manager.add_channel("rep", "chat-rep", created_by="t")
    await app.state_manager.set_channel_incident_mode("rep", "delete")
    app.state_manager.settings["delete_messages_enabled"] = True
    app.state_manager.settings["error_delete_threshold_hours"] = 999

    await app.runner.start()
    await app.runner.wait_ready(timeout=5)
    try:
        try:
            app.bot.removed.clear()
        except Exception:
            pass

        key_del = "delkey"
        for i in range(3):
            await app._track_incident(
                {"status": "PROBLEM", "incident_key": key_del,
                 "subject": "❌ Проблема X", "message": "x"},
                "chat-rep", "rep", f"del-msg-{i + 1}",
            )

        stored_del = app.state_manager.get_error(key_del)
        check(len(stored_del.get("message_ids", [])) == 3,
              "три сообщения накоплены", str(stored_del.get("message_ids")))

        await app._track_incident(
            {"status": "RESOLVED", "incident_key": key_del,
             "subject": "✅ Решено X", "message": "x"},
            "chat-rep", "rep", None,
        )

        removed = getattr(app.bot, "removed", [])
        check(len(removed) == 3, "удалены все три сообщения", str(removed))
        check(app.state_manager.get_error(key_del) is None,
              "инцидент убран из истории")
    finally:
        await app.runner.stop()

    print("\n3d) Инцидент переживает перезапуск")
    await app.init_runtime_for_tests()
    app._delivered_recent = {}
    app._delivered_dirty = False
    app.state_manager.raw["error_history"] = {}
    await app.state_manager.add_channel("persist", "chat-persist", created_by="t")
    await app.state_manager.set_channel_incident_mode("persist", "delete")

    key_persist = "persistkey"
    for i in range(3):
        await app._track_incident(
            {"status": "PROBLEM", "incident_key": key_persist,
             "subject": "❌ Проблема P", "message": "x"},
            "chat-persist", "persist", f"persist-msg-{i + 1}",
        )

    # Имитация рестарта: читаем файл заново
    from tcbot.state import StateManager

    reloaded = StateManager(os.environ["STATE_FILE"], version="test")
    rec_persist = reloaded.get_error(key_persist)

    check(rec_persist is not None, "инцидент сохранён на диск")
    if rec_persist:
        check(len(rec_persist.get("message_ids", [])) == 3,
              "все три сообщения сохранены",
              str(rec_persist.get("message_ids")))
        check(rec_persist.get("repeat_count") == 3,
              "счётчик повторов сохранён",
              str(rec_persist.get("repeat_count")))
        check(rec_persist.get("channel") == "persist",
              "канал инцидента сохранён", str(rec_persist.get("channel")))
    check(reloaded.channel_incident_mode("persist") == "delete",
          "режим канала сохранён")

    # После «рестарта» удаление должно сработать по сохранённым id
    await app.state_manager.remember_error(key_persist, "", "persist")
    record_after = app.state_manager.get_error(key_persist)
    ids_after = record_after.get("message_ids", [])
    check(len(ids_after) == 3,
          "повторная запись не теряет накопленные id", str(ids_after))

    print("\n3e) Решение не дублируется в чат")
    from aiohttp.test_utils import TestClient, TestServer

    # notify — прежнее поведение: бот ретранслирует ВСЁ, включая решения
    # delete — решение не шлётся, сообщение о проблеме удаляется
    # resolve/both — своё «Восстановлено» (в both ещё и удаление)
    mode_expectations = {
        "notify": (1, 0),
        "delete": (0, 1),
        "resolve": (1, 0),
        "both": (1, 1),
    }

    for mode_name, (want_sent, want_removed) in mode_expectations.items():
        await app.init_runtime_for_tests()
        app._delivered_recent = {}
        app._delivered_dirty = False
        app.state_manager.raw["error_history"] = {}
        app.state_manager.settings["incident_mode"] = "notify"
        app.state_manager.settings["delete_messages_enabled"] = True
        app.state_manager.settings["error_delete_threshold_hours"] = 999
        await app.state_manager.add_channel("mode_ch", "chat-mode", created_by="t")
        await app.state_manager.set_channel_incident_mode("mode_ch", mode_name)

        await app.runner.start()
        await app.runner.wait_ready(timeout=5)
        client_m = TestClient(TestServer(await app.build_web_app()))
        await client_m.start_server()
        try:
            app.bot.sent.clear()
            try:
                app.bot.removed.clear()
            except Exception:
                pass

            await client_m.post(
                "/webhook?channel=mode_ch",
                json={"message": "❌ Проблема GRE-R201-FW-FI\nСтрогость: High"},
            )
            before_send = len(app.bot.sent)
            check(before_send == 1, f"[{mode_name}] проблема отправлена в чат",
                  str(before_send))

            await client_m.post(
                "/webhook?channel=mode_ch",
                json={"message": "✅ Решено GRE-R201-FW-FI\nСтрогость: High"},
            )
            added = len(app.bot.sent) - before_send
            removed = len(getattr(app.bot, "removed", []))

            check(added == want_sent,
                  f"[{mode_name}] сообщений при решении: {want_sent}",
                  f"получено {added}")
            check(removed == want_removed,
                  f"[{mode_name}] удалено сообщений: {want_removed}",
                  f"получено {removed}")

            if want_sent:
                text_last = app.bot.sent[-1]["text"]
                check("GRE-R201-FW-FI" in text_last,
                      f"[{mode_name}] имя триггера в тексте", text_last[:60])
                if mode_name in ("resolve", "both"):
                    # Своё сообщение бота
                    check("Восстановлено" in text_last,
                          f"[{mode_name}] текст про восстановление", text_last[:60])
                    check("Инцидент" not in text_last,
                          f"[{mode_name}] нет заглушки «Инцидент»", text_last[:60])
                else:
                    # notify — ретрансляция оригинала Zabbix
                    check("Решено" in text_last,
                          f"[{mode_name}] переслано исходное «Решено»", text_last[:60])
        finally:
            await client_m.close()
            await app.runner.stop()

    print("\n3f) Настройка якорей: глобально и по каналам")
    from tcbot.state import parse_anchors

    # Разбор строки якорей
    check(parse_anchors("проблема:,problem:") == ["проблема:", "problem:"],
          "разбор через запятую", str(parse_anchors("проблема:,problem:")))
    check(parse_anchors("a:, b: , c:") == ["a:", "b:", "c:"],
          "пробелы обрезаются", str(parse_anchors("a:, b: , c:")))
    check(parse_anchors("") == [], "пустая строка — пустой список")
    check(parse_anchors(None) == [], "None — пустой список")

    await app.init_runtime_for_tests()
    app._delivered_recent = {}
    app._delivered_dirty = False

    # Глобальные
    app.state_manager.settings["incident_anchors"] = "проблема:,issue:"
    check(app.state_manager.global_incident_anchors() == ["проблема:", "issue:"],
          "глобальные якоря читаются",
          str(app.state_manager.global_incident_anchors()))

    await app.state_manager.add_channel("anch", "chat-anch", created_by="t")

    # Наследование
    check(app.state_manager.channel_incident_anchors("anch") == [],
          "своих якорей нет")
    check(app.state_manager.effective_incident_anchors("anch")
          == ["проблема:", "issue:"],
          "канал наследует глобальные",
          str(app.state_manager.effective_incident_anchors("anch")))

    # Свои якоря
    await app.state_manager.set_channel_incident_anchors("anch", "инцидент:,fault:")
    check(app.state_manager.channel_incident_anchors("anch")
          == ["инцидент:", "fault:"],
          "свои якоря канала", str(app.state_manager.channel_incident_anchors("anch")))
    check(app.state_manager.effective_incident_anchors("anch")
          == ["инцидент:", "fault:"],
          "свои якоря важнее глобальных")

    # Сброс — снова наследует
    await app.state_manager.set_channel_incident_anchors("anch", "")
    check(app.state_manager.effective_incident_anchors("anch")
          == ["проблема:", "issue:"],
          "сброс возвращает наследование")

    # Влияние на ключ
    body_ru = (
        '📢 Проблема с услугой "S": Status changed to High\n'
        'Проблема: Status of service "S" changed to High'
    )
    body_en = (
        '📢 Issue with service "S": Status changed\n'
        'Issue: Status of service "S" changed to High'
    )
    k_ru = app.parse_alert({"message": body_ru}, "anch", ["проблема:"])["incident_key"]
    k_en = app.parse_alert({"message": body_en}, "anch", ["issue:"])["incident_key"]
    check(k_ru and k_en, "ключи строятся с якорями")
    check(app._incident_anchor(body_ru, ["проблема:"]) != "",
          "русский якорь найден")
    check(app._incident_anchor(body_en, ["issue:"]) != "",
          "английский якорь найден")
    check(app._incident_anchor(body_en, ["проблема:"]) == "",
          "чужой якорь не срабатывает")

    print("\n3g) Один триггер в двух каналах: удаление только в своём")
    await app.init_runtime_for_tests()
    app._delivered_recent = {}
    app._delivered_dirty = False
    app.state_manager.raw["error_history"] = {}
    app.state_manager.settings["incident_mode"] = "notify"
    app.state_manager.settings["delete_messages_enabled"] = True
    app.state_manager.settings["error_delete_threshold_hours"] = 999

    await app.state_manager.add_channel("ch_li", "chat-li2", created_by="t")
    await app.state_manager.add_channel("ch_zb", "chat-zb2", created_by="t")
    await app.state_manager.set_channel_incident_mode("ch_li", "delete")
    await app.state_manager.set_channel_incident_mode("ch_zb", "notify")

    await app.runner.start()
    await app.runner.wait_ready(timeout=5)
    client2 = TestClient(TestServer(await app.build_web_app()))
    await client2.start_server()
    try:
        app.bot.sent.clear()
        try:
            app.bot.removed.clear()
        except Exception:
            pass

        for ch_name in ("ch_li", "ch_zb"):
            await client2.post(
                f"/webhook?channel={ch_name}", json={"message": same_text}
            )
        check(len(app.bot.sent) == 2,
              "по сообщению в каждом канале", str(len(app.bot.sent)))
        check(len(app.state_manager.error_history) == 2,
              "две отдельные записи инцидентов",
              str(len(app.state_manager.error_history)))

        before = len(app.bot.sent)
        for ch_name in ("ch_li", "ch_zb"):
            await client2.post(
                f"/webhook?channel={ch_name}", json={"message": same_resolved}
            )

        removed = getattr(app.bot, "removed", [])
        check(len(removed) == 1,
              "удалено ровно одно сообщение (свой канал)", str(removed))
        added = len(app.bot.sent) - before
        check(added == 1,
              "в канал «ничего» пришло решение, в «удалить» — нет", str(added))
        check(len(app.state_manager.error_history) == 0,
              "обе записи закрыты",
              str(len(app.state_manager.error_history)))
    finally:
        await client2.close()
        await app.runner.stop()

    print("\n3h) Режим «удалить» работает без общего выключателя")
    # С боевого сервера: канал linux_infra стоял на «удалить», глобальный
    # режим «ничего», и выключатель удаления был ВЫКЛЮЧЕН — сообщения
    # оставались с записью «удаление выключено в настройках».
    delete_cases = [
        (False, "delete", 1, "флаг ВЫКЛ + канал delete"),
        (True, "delete", 1, "флаг ВКЛ + канал delete"),
        (False, "both", 1, "флаг ВЫКЛ + канал both"),
        (False, "notify", 0, "флаг ВЫКЛ + канал notify"),
        (False, None, 0, "флаг ВЫКЛ + наследование notify"),
    ]

    for flag, chan_mode, want_removed, label in delete_cases:
        await app.init_runtime_for_tests()
        app._delivered_recent = {}
        app._delivered_dirty = False
        app.state_manager.raw["error_history"] = {}
        app.state_manager.settings["incident_mode"] = "notify"
        app.state_manager.settings["delete_messages_enabled"] = flag
        app.state_manager.settings["error_delete_threshold_hours"] = 999

        await app.state_manager.add_channel("delch", "chat-del", created_by="t")
        if chan_mode:
            await app.state_manager.set_channel_incident_mode("delch", chan_mode)

        await app.runner.start()
        await app.runner.wait_ready(timeout=5)
        client3 = TestClient(TestServer(await app.build_web_app()))
        await client3.start_server()
        try:
            app.bot.sent.clear()
            try:
                app.bot.removed.clear()
            except Exception:
                pass

            await client3.post(
                "/webhook?channel=delch",
                json={"message": "📢 ❌ Проблема Host 10.0.0.1\nТекст\nСтрогость: High"},
            )
            await client3.post(
                "/webhook?channel=delch",
                json={"message": "📢 ✅ Решено Host 10.0.0.1\nТекст\nСтрогость: High"},
            )

            removed_count = len(getattr(app.bot, "removed", []))
            check(removed_count == want_removed, label,
                  f"удалено {removed_count}, ждали {want_removed}")
        finally:
            await client3.close()
            await app.runner.stop()

    print("\n3i) Установка режима канала включает выключатель")
    await app.init_runtime_for_tests()
    app.state_manager.settings["delete_messages_enabled"] = False
    await app.state_manager.add_channel("autoch", "chat-auto", created_by="t")
    client4 = TestClient(TestServer(await app.build_web_app()))
    await client4.start_server()
    try:
        resp = await client4.put(
            "/api/channels/autoch", json={"incident_mode": "delete"}
        )
        check(resp.status == 200, "режим канала принят", str(resp.status))
        check(app.state_manager.settings.get("delete_messages_enabled") is True,
              "выключатель удаления включился автоматически",
              str(app.state_manager.settings.get("delete_messages_enabled")))
    finally:
        await client4.close()

    print("\n4) Настройка режима через API")
    from aiohttp.test_utils import TestClient, TestServer

    await app.init_runtime_for_tests()
    app.state_manager.settings["incident_mode"] = "notify"
    client = TestClient(TestServer(await app.build_web_app()))
    await client.start_server()
    try:
        resp = await client.get("/api/settings")
        data = await resp.json()
        check("incident_mode" in data.get("settings", {}),
              "режим есть в настройках")

        resp = await client.post("/api/settings", json={"incident_mode": "resolve"})
        check(resp.status == 200, "режим сохраняется", str(resp.status))
        check(app.state_manager.settings["incident_mode"] == "resolve",
              "значение применено", str(app.state_manager.settings["incident_mode"]))

        resp = await client.post("/api/settings", json={"incident_mode": "bogus"})
        check(resp.status == 400, "неизвестный режим отклонён", str(resp.status))

        # Режим с удалением включает удаление
        app.state_manager.settings["delete_messages_enabled"] = False
        resp = await client.post("/api/settings", json={"incident_mode": "delete"})
        check(app.state_manager.settings["delete_messages_enabled"] is True,
              "режим delete включает удаление")

        resp = await client.get("/settings")
        html = await resp.text()
        for marker in ("set-incident-mode", "set-mode-hint"):
            check(marker in html, f"элемент {marker} на странице настроек")
    finally:
        await client.close()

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
