#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Проверка редактора .env из панели."""

import asyncio
import os
import shutil
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
os.chdir(PROJECT_ROOT)

os.environ["LOG_DIR"] = "logs_envf"
os.environ["STATE_FILE"] = "bs_envf.json"
os.environ["OUTBOX_FILE"] = "ob_envf.json"
os.environ["DELIVERED_FILE"] = "dl_envf.json"
os.environ["LOCAL_ADMIN_PASSWORD_FILE"] = "la_envf.txt"
os.environ["ADMIN_MODE"] = "strict"
os.environ["ADMIN_IDS"] = "admin@example.com"
os.environ["ENV_FILE"] = "test_envf.env"
os.environ.setdefault("WEBUI_AUTH", "none")

FAILED = []

SAMPLE = """# Тестовый файл окружения
# комментарий к серверу
TRUECONF_SERVER=example.com
TRUECONF_PORT=443
TRUECONF_PASSWORD=localpass123
LOG_LEVEL=INFO
OUTBOX_ENABLED=true
HEARTBEAT_MODE=smart
BACKUP_KEEP=20
"""


def check(cond: bool, title: str, detail: str = "") -> None:
    print(("  ✅ " if cond else "  ❌ ") + title + ("" if cond else f" {detail}"))
    if not cond:
        FAILED.append(title)


def cleanup():
    for name in ("logs_envf", "bs_envf.json", "ob_envf.json", "dl_envf.json",
                 "la_envf.txt", "test_envf.env", "test_envf.env.bak"):
        p = Path(name)
        if p.is_file():
            p.unlink()
        elif p.is_dir():
            shutil.rmtree(p, ignore_errors=True)


async def main() -> int:
    from tcbot.envfile import (
        SECRET_MASK, describe, is_secret, read_env, write_env,
    )

    print("1) Чтение .env")
    Path("test_envf.env").write_text(SAMPLE, encoding="utf-8")
    document = read_env("test_envf.env")

    expected_keys = {
        line.split("=")[0]
        for line in SAMPLE.splitlines()
        if line and not line.startswith("#") and "=" in line
    }
    check(set(document.entries) == expected_keys,
          f"прочитаны все переменные ({len(expected_keys)})",
          str(sorted(set(document.entries) ^ expected_keys)))
    check(document.entries["TRUECONF_SERVER"].value == "example.com",
          "значение прочитано верно")
    check("TRUECONF_PASSWORD" in document.entries, "секрет присутствует")

    print("\n2) Секреты маскируются")
    check(is_secret("TRUECONF_PASSWORD"), "пароль — секрет")
    check(is_secret("SSO_CLIENT_SECRET"), "секрет клиента — секрет")
    check(is_secret("WEBUI_TOKEN"), "токен — секрет")
    check(not is_secret("LOG_LEVEL"), "LOG_LEVEL — не секрет")
    check(document.entries["TRUECONF_PASSWORD"].masked() == SECRET_MASK,
          "пароль отдаётся маской",
          document.entries["TRUECONF_PASSWORD"].masked())
    check(document.entries["LOG_LEVEL"].masked() == "INFO",
          "обычное значение отдаётся как есть")

    print("\n3) Типы полей определяются")
    sections = describe(document)
    all_items = {}
    for section in sections:
        for item in section["items"]:
            all_items[item["key"]] = item

    check(all_items["OUTBOX_ENABLED"]["type"] == "bool",
          "булево определяется", all_items["OUTBOX_ENABLED"]["type"])
    check(all_items["TRUECONF_PORT"]["type"] == "number",
          "число определяется", all_items["TRUECONF_PORT"]["type"])
    check(all_items["LOG_LEVEL"]["type"] == "select",
          "перечисление определяется", all_items["LOG_LEVEL"]["type"])
    check(all_items["LOG_LEVEL"]["options"] == ["DEBUG", "INFO", "WARNING", "ERROR"],
          "варианты перечисления", str(all_items["LOG_LEVEL"]["options"]))
    check(all_items["TRUECONF_PASSWORD"]["type"] == "secret",
          "секрет помечен типом")

    print("\n4) Группировка по разделам")
    check(len(sections) >= 2, "разделов несколько", str(len(sections)))
    names = [s["name"] for s in sections]
    check("Подключение к TrueConf" in names,
          "есть раздел подключения", str(names))
    check("Логирование" in names, "есть раздел логирования", str(names))

    print("\n4b) Описания параметров")
    from tcbot.envfile import ENV_DESCRIPTIONS

    # Каждая переменная из .env проекта имеет описание.
    # Исключение — устаревшие ключи, оставшиеся от прошлых версий:
    # их наличие в чужом .env не должно ломать проверку.
    OBSOLETE = {"DEBUG_WEBSOCKET"}
    real_env = read_env(str(PROJECT_ROOT / ".env"))
    if real_env.entries:
        without_desc = [
            key for key in real_env.entries
            if key not in ENV_DESCRIPTIONS and key not in OBSOLETE
        ]
        check(not without_desc,
              "у всех переменных .env есть описание",
              str(without_desc[:5]))

    # Описания непустые и осмысленные
    empty_desc = [k for k, v in ENV_DESCRIPTIONS.items() if not v.strip()]
    check(not empty_desc, "нет пустых описаний", str(empty_desc[:5]))

    short_desc = [
        k for k, v in ENV_DESCRIPTIONS.items() if len(v.strip()) < 15
    ]
    check(not short_desc, "описания содержательные", str(short_desc[:5]))

    # Описание попадает в выдачу панели
    described_items = [
        item for section in describe(document) for item in section["items"]
    ]
    check(all("description" in item for item in described_items),
          "поле description есть у всех элементов")

    print("\n4c) Нет дублирующихся настроек")
    # DEBUG_WEBSOCKET дублировал WEBSOCKET_DEBUG и не использовался.
    # В чужом .env он мог остаться — важно, что код его не читает.
    import config as _cfg
    check(not hasattr(_cfg, "DEBUG_WEBSOCKET"),
          "в config.py нет DEBUG_WEBSOCKET (дубль убран)")
    check(hasattr(_cfg, "WEBSOCKET_DEBUG"),
          "WEBSOCKET_DEBUG остаётся рабочим")

    import config as config_module
    check(not hasattr(config_module, "DEBUG_WEBSOCKET"),
          "в config.py нет DEBUG_WEBSOCKET")
    check(hasattr(config_module, "WEBSOCKET_DEBUG"),
          "WEBSOCKET_DEBUG остаётся рабочим параметром")

    print("\n5) Запись изменений")
    updates = {"LOG_LEVEL": "DEBUG", "TRUECONF_SERVER": "new.example.com"}
    result = write_env(document, updates)

    check(result.get("ok") is True, "запись прошла", str(result.get("error")))
    check(set(result.get("changed", [])) == set(updates),
          "изменены оба ключа", str(result.get("changed")))

    content = Path("test_envf.env").read_text(encoding="utf-8")
    check("LOG_LEVEL=DEBUG" in content, "новое значение записано")
    check("TRUECONF_SERVER=new.example.com" in content,
          "сервер обновлён")
    check("# Тестовый файл окружения" in content, "комментарий сохранён")
    check("# комментарий к серверу" in content,
          "комментарий над переменной сохранён")
    check("TRUECONF_PASSWORD=localpass123" in content,
          "секрет не тронут")
    check(content.count("\n") >= 8, "структура файла сохранена")

    print("\n6) Маска не затирает секрет")
    document2 = read_env("test_envf.env")
    result2 = write_env(document2, {"TRUECONF_PASSWORD": SECRET_MASK})
    content2 = Path("test_envf.env").read_text(encoding="utf-8")
    check("TRUECONF_PASSWORD=localpass123" in content2,
          "маска не записана в файл")
    check(result2.get("changed") == [], "изменений нет",
          str(result2.get("changed")))

    print("\n7) Резервная копия")
    document3 = read_env("test_envf.env")
    write_env(document3, {"BACKUP_KEEP": "30"})
    check(Path("test_envf.env.bak").exists(), "бэкап создан")
    backup_text = Path("test_envf.env.bak").read_text(encoding="utf-8")
    check("BACKUP_KEEP=20" in backup_text, "в бэкапе старое значение")

    print("\n8) Новая переменная дописывается")
    document4 = read_env("test_envf.env")
    result4 = write_env(document4, {"NEW_SETTING": "value1"})
    check("NEW_SETTING" in result4.get("appended", []),
          "ключ в списке добавленных", str(result4.get("appended")))
    content4 = Path("test_envf.env").read_text(encoding="utf-8")
    check("NEW_SETTING=value1" in content4, "новая переменная в файле")

    print("\n9) API панели")
    from test_smoke import install_stub_sdk

    install_stub_sdk()
    import bot_multy as app
    from aiohttp.test_utils import TestClient, TestServer

    await app.init_runtime_for_tests()
    client = TestClient(TestServer(await app.build_web_app()))
    await client.start_server()
    try:
        resp = await client.get("/api/env")
        data = await resp.json()
        check(resp.status == 200, "GET /api/env отвечает", str(resp.status))
        check("sections" in data and "total" in data,
              "ответ содержит разделы и счётчик")
        check(data["total"] > 0, "переменные прочитаны", str(data["total"]))

        # Секретов в ответе быть не должно
        raw = await resp.text()
        check("localpass123" not in raw, "секрет не утёк в ответ")

        resp = await client.post(
            "/api/env", json={"updates": {"LOG_LEVEL": "WARNING"}}
        )
        check(resp.status == 200, "POST /api/env сохраняет", str(resp.status))

        resp = await client.post("/api/env", json={"updates": {}})
        check(resp.status == 400, "пустые updates отклоняются", str(resp.status))

        resp = await client.post(
            "/api/env", json={"updates": {"плохой ключ!": "x"}}
        )
        check(resp.status == 400, "недопустимый ключ отклоняется", str(resp.status))

        resp = await client.get("/env")
        html = await resp.text()
        check(resp.status == 200, "страница редактора отдаётся")
        for marker in ("env-sections", "env-save", "env-search"):
            check(marker in html, f"элемент {marker} на странице")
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
