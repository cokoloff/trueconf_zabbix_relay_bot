#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Проверка работы с OAuth-токеном: кэш, обновление, инвалидация."""

import asyncio
import json
import os
import shutil
import ssl
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)

os.environ.setdefault("LOG_DIR", "logs_tok")
os.environ.setdefault("STATE_FILE", "bs_tok.json")
os.environ.setdefault("OUTBOX_FILE", "ob_tok.json")
os.environ.setdefault("DELIVERED_FILE", "dl_tok.json")
os.environ.setdefault("LOCAL_ADMIN_PASSWORD_FILE", "la_tok.txt")
os.environ.setdefault("ADMIN_MODE", "strict")
os.environ.setdefault("ADMIN_IDS", "admin@example.com")

FAILED = []


def check(cond: bool, title: str, detail: str = "") -> None:
    print(("  ✅ " if cond else "  ❌ ") + title + ("" if cond else f" {detail}"))
    if not cond:
        FAILED.append(title)


def cleanup():
    for name in ("logs_tok", "bs_tok.json", "ob_tok.json", "dl_tok.json",
                 "la_tok.txt", "t_ok.json", "t_bad.json", "t_x.json"):
        p = Path(name)
        if p.is_file():
            p.unlink()
        elif p.is_dir():
            shutil.rmtree(p, ignore_errors=True)


def make_config(token_file: str, url: str, verify=True):
    return {
        "client_id": "test", "username": "test", "password": "test",
        "token_url": url, "token_file": token_file, "verify_ssl": verify,
    }


async def main() -> int:
    from tcbot.state import TokenManager

    print("1) SSL-контекст по настройке VERIFY_SSL")
    cases = [
        (False, ssl.CERT_NONE, False, "False"),
        ("false", ssl.CERT_NONE, False, "'false'"),
        ("False", ssl.CERT_NONE, False, "'False'"),
        (True, ssl.CERT_REQUIRED, True, "True"),
        ("true", ssl.CERT_REQUIRED, True, "'true'"),
    ]
    for value, want_mode, want_host, label in cases:
        tm = TokenManager(make_config("none.json", "https://x/y", value))
        ctx = tm._ssl_context()
        check(ctx.verify_mode == want_mode and ctx.check_hostname == want_host,
              f"verify_ssl={label}: проверка настроена",
              f"mode={ctx.verify_mode.name} host={ctx.check_hostname}")

    print("\n2) Токен загружается из файла")
    Path("t_ok.json").write_text(json.dumps({
        "token": "ФАЙЛОВЫЙ", "expires_at": "2030-01-01T00:00:00",
    }), encoding="utf-8")
    tm = TokenManager(make_config("t_ok.json", "https://x/y"))
    check(tm.token == "ФАЙЛОВЫЙ", "токен прочитан", str(tm.token))
    check(tm.is_token_valid() is True, "токен считается валидным")

    print("\n3) Просроченный токен не используется")
    Path("t_x.json").write_text(json.dumps({
        "token": "СТАРЫЙ", "expires_at": "2020-01-01T00:00:00",
    }), encoding="utf-8")
    tm_expired = TokenManager(make_config("t_x.json", "https://x/y"))
    check(tm_expired.token is None, "просроченный токен не загружен",
          str(tm_expired.token))

    print("\n4) Неудачное обновление сбрасывает кэш")
    # Главный дефект: force_refresh падал, но старый токен оставался в памяти,
    # и бот бесконечно повторял ошибку авторизации.
    Path("t_bad.json").write_text(json.dumps({
        "token": "НЕРАБОЧИЙ", "expires_at": "2030-01-01T00:00:00",
    }), encoding="utf-8")
    tm_bad = TokenManager(
        make_config("t_bad.json", "https://127.0.0.1:1/nonexistent", False)
    )
    check(tm_bad.token == "НЕРАБОЧИЙ", "токен загружен до обновления")

    result = await tm_bad.get_token(force_refresh=True)
    check(result is None, "обновление не удалось", str(result))
    check(tm_bad.token is None,
          "кэш в памяти сброшен — старый токен не остался", str(tm_bad.token))
    check(tm_bad.is_token_valid() is False, "токен больше не считается валидным")
    check(not Path("t_bad.json").exists(),
          "файл токена удалён после неудачи")

    # Следующий вызов не возвращает старый токен
    again = await tm_bad.get_token()
    check(again is None,
          "повторный запрос не отдаёт старый токен", str(again))

    print("\n5) Рабочий токен переживает обычный запрос")
    Path("t_ok.json").write_text(json.dumps({
        "token": "РАБОЧИЙ", "expires_at": "2030-01-01T00:00:00",
    }), encoding="utf-8")
    tm_ok = TokenManager(make_config("t_ok.json", "https://127.0.0.1:1/x"))
    got = await tm_ok.get_token()
    check(got == "РАБОЧИЙ", "валидный токен отдан из кэша", str(got))
    check(tm_ok.token == "РАБОЧИЙ", "кэш не пострадал")

    print("\n6) Распознавание ошибки авторизации")
    from tcbot.runner import _is_auth_error

    auth_cases = [
        ("[201] Invalid credentials", True),
        ("Invalid credentials", True),
        ("unauthorized", True),
        ("token expired", True),
        ("Ошибка авторизации", True),
        ("не удалось авторизоваться за отведённое время", True),
        ("Failed to connect after 5 attempts", False),
        ("HTTP 503 Service Unavailable", False),
        ("TimeoutError: ", False),
        ("сервер недоступен", False),
    ]
    for text, want in auth_cases:
        check(_is_auth_error(text) == want,
              f"распознано {want}: {text[:34]}")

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
