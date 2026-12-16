# -*- coding: utf-8 -*-
"""
Чтение и запись файла .env с сохранением структуры.

Панель управления даёт редактировать переменные окружения, но файл .env —
это рукописный документ с комментариями и группировкой. Наивная
перезапись словарём уничтожила бы комментарии и порядок, поэтому:

    * при чтении запоминаем каждую строку: комментарий, ключ, значение;
    * при записи меняем ТОЛЬКО значения существующих ключей;
    * новые ключи дописываются в конец раздела или файла;
    * комментарии и пустые строки остаются на своих местах.

Секреты (пароли, секреты клиента) по умолчанию не отдаются наружу:
вместо значения возвращается маска, а при сохранении маска означает
«не менять».
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("bot")

# Значение, которое панель присылает вместо настоящего секрета.
# Совпало — значит поле не редактировали и менять его не нужно.
SECRET_MASK = "********"

# Признаки секретных ключей: их значения не показываем
_SECRET_KEY_MARKERS = (
    "PASSWORD", "SECRET", "TOKEN", "CLIENT_SECRET", "API_KEY", "PRIVATE",
)

# Типы значений — для отрисовки полей в панели
TYPE_TEXT = "text"
TYPE_NUMBER = "number"
TYPE_BOOL = "bool"
TYPE_SELECT = "select"
TYPE_SECRET = "secret"

_LINE_KEY_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")


@dataclass
class EnvEntry:
    """Одна переменная из .env."""

    key: str
    value: str
    line_index: int
    comment: Optional[str] = None        # комментарий над переменной
    section: str = ""                    # к какому разделу относится

    def masked(self) -> str:
        return SECRET_MASK if is_secret(self.key) else self.value


@dataclass
class EnvDocument:
    """Файл .env как список строк с индексом переменных."""

    path: Path
    lines: List[str] = field(default_factory=list)
    entries: Dict[str, EnvEntry] = field(default_factory=dict)


ENV_DESCRIPTIONS = {
    # Подключение к TrueConf
    "TRUECONF_SERVER": "Адрес сервера TrueConf, откуда бот получает сообщения.",
    "TRUECONF_PORT": "Порт сервера TrueConf. Обычно 443.",
    "TRUECONF_TOKEN_URL": "Полный URL выдачи токена OAuth. Можно оставить пустым — соберётся из адреса сервера.",
    "TRUECONF_CLIENT_ID": "Идентификатор OAuth-клиента бота на сервере TrueConf.",
    "TRUECONF_USERNAME": "Учётная запись, под которой работает бот.",
    "TRUECONF_PASSWORD": "Пароль учётной записи бота. Хранится в файле .env.",
    "VERIFY_SSL": "Проверка TLS-сертификата: true — системное хранилище, false — не проверять, путь — свой CA-бандл.",
    "GROUP_CHAT_ID": "Чат по умолчанию: сюда идут уведомления, если канал не указан.",

    # SSO / Keycloak
    "SSO_SERVER_URL": "Базовый адрес Keycloak, например https://auth.example.com.",
    "SSO_REALM": "Имя realm в Keycloak, где заведён клиент панели.",
    "SSO_CLIENT_ID": "Идентификатор клиента в Keycloak для входа в панель.",
    "SSO_CLIENT_SECRET": "Секрет клиента Keycloak. Нужен для обмена кода на токен.",
    "SSO_REDIRECT_URI": "Адрес возврата после входа. Должен совпадать с настройкой в Keycloak.",
    "SSO_ADMIN_ROLES": "Роли Keycloak, дающие полный доступ к панели.",
    "SSO_VIEWER_ROLES": "Роли Keycloak с доступом только на чтение.",
    "SSO_SCOPE": "Запрашиваемые права. Лишние роли убираются автоматически, если Keycloak их не знает.",
    "SSO_SESSION_TTL": "Время жизни сессии в панели, секунды. 28800 — 8 часов.",
    "SSO_COOKIE_SECURE": "Передавать cookie только по HTTPS. Включайте, если панель работает по https.",
    "SSO_SESSION_SECRET": "Ключ подписи сессионных cookie. Должен быть случайной длинной строкой.",

    # Локальный администратор
    "LOCAL_ADMIN_ENABLED": "Разрешить вход в панель по паролю без Keycloak — резервный доступ.",
    "LOCAL_ADMIN_USERNAME": "Имя локального администратора для резервного входа.",
    "LOCAL_ADMIN_PASSWORD": "Пароль локального администратора. Лучше задать хеш, а не открытый пароль.",
    "LOCAL_ADMIN_PASSWORD_HASH": "Хеш пароля (pbkdf2_sha256). Предпочтительнее открытого пароля.",
    "LOCAL_ADMIN_PASSWORD_FILE": "Файл с начальным паролем, создаётся при первом запуске.",

    # Веб-панель
    "WEB_SERVER_HOST": "Адрес, на котором слушает веб-сервер панели. 0.0.0.0 — все интерфейсы.",
    "WEB_SERVER_PORT": "Порт веб-панели и приёма вебхуков Zabbix.",
    "WEBUI_TOKEN": "Токен простого доступа к панели без SSO. Используйте, только если другие способы недоступны.",
    "WEBUI_PUBLIC_URL": "Внешний адрес панели. Нужен для правильной сборки ссылок.",
    "WEBUI_AUTH": "Способ входа: both — Keycloak и локальный пароль, keycloak — только SSO, local — только пароль, token — по токену, none — без проверки.",

    # Администраторы
    "ADMIN_MODE": "strict — команды только от ADMIN_IDS, permissive — от всех участников чата.",
    "ADMIN_IDS": "Список администраторов через запятую. Они могут менять настройки командами в чате.",

    # Связь и переподключение
    "HEARTBEAT_MODE": "smart — проверять связь только при активности, strict — всегда по таймеру, off — не проверять.",
    "HEARTBEAT_INTERVAL": "Как часто проверять связь с сервером, секунды.",
    "WATCHDOG_INTERVAL": "Как часто проверять состояние соединения, секунды.",
    "IDLE_THRESHOLD": "Через сколько секунд бездействия считать соединение подозрительным.",
    "MAX_RECONNECT_ATTEMPTS": "Сколько раз пытаться переподключиться, прежде чем сдаться.",
    "RECONNECT_DELAY": "Начальная пауза перед переподключением, секунды.",
    "RECONNECT_BACKOFF": "Во сколько раз увеличивать паузу при каждой неудаче.",
    "RECONNECT_FAST_WINDOW": "Если связь пропала недавно, переподключаться быстрее, секунды.",
    "RECONNECT_MAX_DELAY": "Верхний предел паузы между попытками, секунды.",
    "QUIET_AFTER": "После скольких секунд тишины считать соединение мёртвым.",
    "PING_TIMEOUT": "Сколько ждать ответа на проверку связи, секунды.",
    "WS_MAX_RETRIES": "Предел попыток на уровне WebSocket.",
    "WS_MAX_DELAY": "Максимальная пауза между попытками WebSocket, секунды.",
    "SDK_TIMEOUT": "Общий таймаут операций SDK, секунды.",
    "RECEIVE_UNREAD_MESSAGES": "Забирать непрочитанные сообщения при подключении. Может привести к повторной обработке.",

    # Доставка сообщений
    "SEND_TIMEOUT": "Сколько ждать отправки одного сообщения, секунды.",
    "MAX_RETRIES": "Сколько раз повторять отправку при ошибке.",
    "RETRY_DELAY": "Пауза между повторами отправки, секунды.",
    "WEBHOOK_WAIT_TIMEOUT": "Сколько ждать обработки вебхука перед ответом Zabbix, секунды.",
    "COMMAND_TIMEOUT": "Таймаут выполнения команд бота, секунды.",

    # Очередь недоставленных
    "OUTBOX_ENABLED": "Копить уведомления, когда TrueConf недоступен, и отправлять их после восстановления связи.",
    "OUTBOX_FILE": "Файл, где хранится очередь недоставленных сообщений.",
    "OUTBOX_MAX_SIZE": "Сколько сообщений держать в очереди максимум.",
    "OUTBOX_TTL_HOURS": "Через сколько часов устаревшее сообщение выбрасывается из очереди.",
    "OUTBOX_DEDUP_WINDOW": "Окно защиты от повторов для очереди, секунды.",
    "OUTBOX_FLUSH_INTERVAL": "Как часто пытаться отправить накопившееся, секунды.",
    "OUTBOX_COLLAPSE": "Схлопывать повторы одной проблемы в одно сообщение вместо накопления.",

    # Защита от дублей
    "DELIVERED_DEDUP_WINDOW": "Сколько секунд помнить отправленные сообщения, чтобы Zabbix не создал дубль.",
    "DELIVERED_FILE": "Файл реестра отправленных сообщений. Переживает перезапуск.",

    # Удаление сообщений
    "DELETE_MESSAGES_ENABLED": "Главный выключатель удаления сообщений о проблемах.",
    "ERROR_DELETE_THRESHOLD_HOURS": "Не удалять сообщения старше указанного числа часов.",
    "ERROR_HISTORY_RETENTION_DAYS": "Сколько дней хранить историю инцидентов.",
    "ERROR_CLEANUP_SCHEDULE_HOUR": "Час суток (0-23), когда чистить историю ошибок.",

    # Логирование
    "LOG_DIR": "Каталог для файлов журнала.",
    "LOG_LEVEL": "Уровень подробности: DEBUG, INFO, WARNING, ERROR. DEBUG включает подробный режим.",
    "WEBSOCKET_DEBUG": "Писать в журнал обмен с сервером TrueConf на уровне WebSocket. Очень шумно.",
    "DEBUG_MODE": "Подробный журнал: разбор вебхуков, ключи инцидентов, якоря, решения по режимам.",
    "DEBUG_MAX_BYTES_MB": "Предельный размер файла журнала в режиме DEBUG, мегабайты.",

    # История метрик
    "METRICS_ENABLED": "Собирать статистику для графиков и календаря в панели.",
    "METRICS_FILE": "Файл с накопленной статистикой.",
    "METRICS_INTERVAL": "Как часто снимать срез состояния, секунды.",
    "METRICS_SAVE_INTERVAL": "Как часто записывать статистику на диск, секунды.",

    # Резервные копии
    "BACKUP_ENABLED": "Делать резервные копии состояния автоматически.",
    "BACKUP_DIR": "Каталог для резервных копий.",
    "BACKUP_KEEP": "Сколько последних копий хранить.",
    "BACKUP_INTERVAL_HOURS": "Как часто создавать копию, часы.",

    # Перезапуск службы
    "SERVICE_RESTART_ENABLED": "Разрешить перезапуск бота из панели.",
    "SYSTEMD_SERVICE": "Имя службы systemd, которой управляет панель.",
    "SYSTEMCTL_PATH": "Путь к systemctl.",
    "SERVICE_RESTART_MODE": "auto — определить самому, systemd — через systemctl, exit — завершить процесс (для Docker).",

    # Файлы состояния
    "STATE_FILE": "Файл состояния: каналы, настройки, история инцидентов.",
    "TOKEN_FILE": "Файл с токеном доступа к TrueConf.",
}


def is_secret(key: str) -> bool:
    """Секретный ли ключ — значение не показываем в панели."""
    upper = key.upper()
    return any(marker in upper for marker in _SECRET_KEY_MARKERS)


def _classify(key: str, value: str) -> Tuple[str, Optional[List[str]]]:
    """
    Определяет тип поля для панели.

    Возвращает (тип, варианты) — варианты только для select.
    """
    if is_secret(key):
        return TYPE_SECRET, None

    upper_value = str(value or "").strip().lower()
    if upper_value in ("true", "false"):
        return TYPE_BOOL, None

    # Известные перечислимые настройки
    select_options = {
        "LOG_LEVEL": ["DEBUG", "INFO", "WARNING", "ERROR"],
        "HEARTBEAT_MODE": ["smart", "strict", "off"],
        "ADMIN_MODE": ["strict", "permissive"],
        "WEBUI_AUTH": ["both", "keycloak", "local", "token", "none"],
        "SERVICE_RESTART_MODE": ["auto", "systemd", "exit"],
    }
    if key.upper() in select_options:
        return TYPE_SELECT, select_options[key.upper()]

    # Числовые: значение целиком число
    if re.fullmatch(r"-?\d+(\.\d+)?", str(value or "").strip()):
        return TYPE_NUMBER, None

    return TYPE_TEXT, None


def read_env(path: str = ".env") -> EnvDocument:
    """
    Читает .env, сохраняя структуру.

    Запоминает индекс каждой строки, чтобы потом менять значение на месте.
    """
    env_path = Path(path)
    document = EnvDocument(path=env_path)

    if not env_path.exists():
        logger.warning(f"⚠️ Файл {env_path} не найден — будет создан при сохранении")
        return document

    try:
        document.lines = env_path.read_text(encoding="utf-8").splitlines()
    except Exception as exc:
        logger.error(f"❌ Не удалось прочитать {env_path}: {exc}")
        return document

    current_section = ""
    pending_comment: Optional[str] = None

    for index, line in enumerate(document.lines):
        stripped = line.strip()

        # Заголовок раздела: комментарий заглавными буквами
        if stripped.startswith("#"):
            text = stripped.lstrip("#").strip()
            if text and (text.isupper() or text.endswith(":") or len(text) < 60):
                current_section = text
            pending_comment = text
            continue

        if not stripped:
            pending_comment = None
            continue

        match = _LINE_KEY_RE.match(line)
        if not match:
            continue

        key, raw_value = match.group(1), match.group(2)
        # Снимаем кавычки, если значение в них
        value = raw_value
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]

        document.entries[key] = EnvEntry(
            key=key,
            value=value,
            line_index=index,
            comment=pending_comment,
            section=current_section,
        )
        pending_comment = None

    return document


def _section_for(key: str) -> str:
    """
    Определяет раздел по имени переменной.

    В .env почти нет заголовков разделов — только комментарии к отдельным
    настройкам. Поэтому группируем по смыслу ключа: так панель показывает
    понятные блоки, а не одну простыню из 84 полей.
    """
    prefix_map = (
        ("TRUECONF_", "Подключение к TrueConf"),
        ("VERIFY_SSL", "Подключение к TrueConf"),
        ("GROUP_CHAT_ID", "Подключение к TrueConf"),
        ("SSO_", "SSO / Keycloak"),
        ("LOCAL_ADMIN_", "Локальный администратор"),
        ("WEBUI_", "Веб-панель"),
        ("WEB_SERVER_", "Веб-панель"),
        ("ADMIN_", "Администраторы"),
        ("LOG_", "Логирование"),
        ("DEBUG_", "Логирование"),
        ("WEBSOCKET_", "Логирование"),
        ("METRICS_", "История метрик"),
        ("HEARTBEAT_", "Связь и переподключение"),
        ("WATCHDOG_", "Связь и переподключение"),
        ("IDLE_", "Связь и переподключение"),
        ("RECONNECT_", "Связь и переподключение"),
        ("QUIET_", "Связь и переподключение"),
        ("PING_", "Связь и переподключение"),
        ("WS_", "Связь и переподключение"),
        ("SDK_", "Связь и переподключение"),
        ("RECEIVE_", "Связь и переподключение"),
        ("SEND_", "Доставка сообщений"),
        ("MAX_RETRIES", "Доставка сообщений"),
        ("RETRY_", "Доставка сообщений"),
        ("WEBHOOK_", "Доставка сообщений"),
        ("OUTBOX_", "Очередь недоставленных"),
        ("DELIVERED_", "Защита от дублей"),
        ("DELETE_", "Удаление сообщений"),
        ("ERROR_", "Удаление сообщений"),
        ("BACKUP_", "Резервные копии"),
        ("SERVICE_", "Перезапуск службы"),
        ("SYSTEMD_", "Перезапуск службы"),
        ("SYSTEMCTL_", "Перезапуск службы"),
        ("STATE_FILE", "Файлы состояния"),
        ("TOKEN_FILE", "Файлы состояния"),
        ("COMMAND_", "Прочее"),
    )
    upper = key.upper()
    for prefix, name in prefix_map:
        if upper == prefix or upper.startswith(prefix):
            return name
    return "Прочее"


def describe(document: EnvDocument) -> List[Dict[str, Any]]:
    """
    Описание переменных для панели, сгруппированное по разделам.

    Секреты маскируются. У каждой переменной — тип поля и варианты.
    """
    order = [
        "Подключение к TrueConf", "SSO / Keycloak", "Локальный администратор",
        "Веб-панель", "Администраторы", "Связь и переподключение",
        "Доставка сообщений", "Очередь недоставленных", "Защита от дублей",
        "Удаление сообщений", "Логирование", "История метрик",
        "Резервные копии", "Перезапуск службы", "Файлы состояния", "Прочее",
    ]
    groups: Dict[str, List[Dict[str, Any]]] = {name: [] for name in order}

    for entry in document.entries.values():
        field_type, options = _classify(entry.key, entry.value)
        section_name = _section_for(entry.key)
        groups.setdefault(section_name, []).append({
            "key": entry.key,
            "value": entry.masked(),
            "type": field_type,
            "options": options,
            "secret": is_secret(entry.key),
            "comment": entry.comment,
            # Краткое пояснение «зачем это» — показывается под полем
            "description": ENV_DESCRIPTIONS.get(entry.key, ""),
        })

    return [
        {"name": name, "items": groups[name]}
        for name in order
        if groups.get(name)
    ]

def write_env(
    document: EnvDocument,
    updates: Dict[str, str],
    create_backup: bool = True,
) -> Dict[str, Any]:
    """
    Записывает изменения в .env, сохраняя комментарии и порядок.

    updates — словарь «ключ: новое значение». Маска секрета означает
    «оставить как есть». Неизвестные ключи дописываются в конец файла.

    Перед записью делается резервная копия: .env содержит пароли, и
    ошибка в панели не должна их потерять.
    """
    changed: List[str] = []
    appended: List[str] = []

    for key, new_value in updates.items():
        entry = document.entries.get(key)

        # Маску не записываем — значит поле не редактировали
        if entry is not None and is_secret(key) and new_value == SECRET_MASK:
            continue

        if entry is None:
            # Новая переменная — в конец
            document.lines.append(f"{key}={new_value}")
            document.entries[key] = EnvEntry(
                key=key, value=new_value, line_index=len(document.lines) - 1
            )
            appended.append(key)
            continue

        if entry.value == new_value:
            continue

        document.lines[entry.line_index] = f"{key}={new_value}"
        entry.value = new_value
        changed.append(key)

    if not changed and not appended:
        return {"ok": True, "changed": [], "appended": [], "note": "изменений нет"}

    path = document.path
    backup_path: Optional[Path] = None

    try:
        if create_backup and path.exists():
            # .env -> .env.bak (with_suffix дал бы ".env.env.bak")
            backup_path = path.parent / (path.name + ".bak")
            backup_path.write_text(
                path.read_text(encoding="utf-8"), encoding="utf-8"
            )

        tmp = path.with_suffix(".tmp")
        tmp.write_text("\n".join(document.lines) + "\n", encoding="utf-8")
        tmp.replace(path)
    except Exception as exc:
        logger.error(f"❌ Не удалось записать {path}: {exc}")
        return {"ok": False, "error": str(exc)}

    logger.warning(
        f"✏️ Настройки .env обновлены: изменено {len(changed)}, "
        f"добавлено {len(appended)}" + (", резервная копия рядом" if backup_path else "")
    )

    return {
        "ok": True,
        "changed": changed,
        "appended": appended,
        "backup": backup_path.name if backup_path else None,
        "note": "изменения применятся после перезапуска бота",
    }