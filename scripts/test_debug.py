#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Проверка режима подробного журнала (DEBUG)."""

import asyncio
import logging
import os
import shutil
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
os.chdir(PROJECT_ROOT)

os.environ["LOG_DIR"] = "logs_dbg_t"
os.environ["STATE_FILE"] = "bs_dbg_t.json"
os.environ["OUTBOX_FILE"] = "ob_dbg_t.json"
os.environ["DELIVERED_FILE"] = "dl_dbg_t.json"
os.environ["LOCAL_ADMIN_PASSWORD_FILE"] = "la_dbg_t.txt"
os.environ["ADMIN_MODE"] = "strict"
os.environ["ADMIN_IDS"] = "admin@example.com"
os.environ["DEBUG_MODE"] = "true"
os.environ.setdefault("WEBUI_AUTH", "none")

FAILED = []


def check(cond: bool, title: str, detail: str = "") -> None:
    print(("  ✅ " if cond else "  ❌ ") + title + ("" if cond else f" {detail}"))
    if not cond:
        FAILED.append(title)


def cleanup():
    for name in ("logs_dbg_t", "bs_dbg_t.json", "ob_dbg_t.json",
                 "dl_dbg_t.json", "la_dbg_t.txt"):
        p = Path(name)
        if p.is_file():
            p.unlink()
        elif p.is_dir():
            shutil.rmtree(p, ignore_errors=True)


async def main() -> int:
    from test_smoke import install_stub_sdk

    install_stub_sdk()
    import bot_multy as app

    print("1) Режим включается")
    check(app.DEBUG_MODE is True, "DEBUG_MODE активен из окружения",
          str(app.DEBUG_MODE))
    check(app.webhook_log.getEffectiveLevel() == logging.DEBUG,
          "журнал вебхуков на уровне DEBUG",
          str(app.webhook_log.getEffectiveLevel()))
    check(app.history_log.getEffectiveLevel() == logging.DEBUG,
          "журнал инцидентов на уровне DEBUG")

    print("\n2) DEBUG-записи в разборе вебхука")
    await app.init_runtime_for_tests()
    app._delivered_recent = {}
    app._delivered_dirty = False
    app.state_manager.settings["incident_mode"] = "notify"
    await app.state_manager.add_channel("dbgch", "chat-dbg", created_by="t")

    from aiohttp.test_utils import TestClient, TestServer

    await app.runner.start()
    await app.runner.wait_ready(timeout=5)
    client = TestClient(TestServer(await app.build_web_app()))
    await client.start_server()
    try:
        # Ловим записи журнала
        records = []

        class Capture(logging.Handler):
            def emit(self, record):
                records.append(record)

        capture = Capture()
        capture.setLevel(logging.DEBUG)
        logging.getLogger("webhook").addHandler(capture)
        logging.getLogger("error_history").addHandler(capture)

        try:
            await client.post(
                "/webhook?channel=dbgch",
                json={"message": "📢 ❌ Проблема Host 10.0.0.1\nСтрогость: High"},
            )
            await client.post(
                "/webhook?channel=dbgch",
                json={"message": "📢 ✅ Решено Host 10.0.0.1\nСтрогость: High"},
            )
        finally:
            logging.getLogger("webhook").removeHandler(capture)
            logging.getLogger("error_history").removeHandler(capture)

        messages = [r.getMessage() for r in records]
        debug_messages = [m for m in messages if "DEBUG" in m]

        check(len(debug_messages) >= 2,
              "есть DEBUG-записи о разборе вебхука", str(len(debug_messages)))

        joined = "\n".join(debug_messages)
        check("разбор" in joined, "DEBUG показывает разбор вебхука")
        check("ключ=" in joined, "DEBUG показывает ключ инцидента")
        check("якор" in joined.lower(), "DEBUG показывает якоря")
        check("режим" in joined.lower(), "DEBUG показывает выбранный режим")
    finally:
        await client.close()
        await app.runner.stop()

    print("\n3) Отладка видна в API настроек")
    client = TestClient(TestServer(await app.build_web_app()))
    await client.start_server()
    try:
        resp = await client.get("/api/settings")
        data = await resp.json()
        settings = data.get("settings", {})
        check("debug_mode" in settings, "в API есть debug_mode")
        check(settings.get("debug_mode") is True, "значение отладки передано",
              str(settings.get("debug_mode")))
        check("debug_max_bytes_mb" in settings, "в API есть размер лога")
    finally:
        await client.close()

    print("\n4) Переключение через API")
    client = TestClient(TestServer(await app.build_web_app()))
    await client.start_server()
    try:
        resp = await client.post("/api/settings", json={"debug_mode": False})
        check(resp.status == 200, "переключатель принимается", str(resp.status))
        pending = app.state_manager.settings.get("debug_mode_pending")
        check(pending is False, "отложенное значение сохранено", str(pending))

        resp = await client.post("/api/settings", json={"debug_mode": True})
        check(app.state_manager.settings.get("debug_mode_pending") is True,
              "включение тоже сохраняется")

        # Страница настроек содержит переключатель
        resp = await client.get("/settings")
        html = await resp.text()
        check("set-debug" in html, "переключатель на странице настроек")
    finally:
        await client.close()

    print("\n5) Выключенный режим не пишет DEBUG")
    # Отдельная проверка через прямой вызов с другим уровнем
    app.webhook_log.setLevel(logging.INFO)
    records = []

    class Capture2(logging.Handler):
        def emit(self, record):
            records.append(record)

    capture2 = Capture2()
    capture2.setLevel(logging.DEBUG)
    app.webhook_log.addHandler(capture2)
    try:
        app.webhook_log.debug("тестовая отладочная запись")
    finally:
        app.webhook_log.removeHandler(capture2)
        app.webhook_log.setLevel(logging.DEBUG)

    check(not records, "при уровне INFO отладка не пишется", str(len(records)))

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
