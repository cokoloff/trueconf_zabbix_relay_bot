# -*- coding: utf-8 -*-
"""
Разбор батчей Prometheus Alertmanager / vmalert.

Отличие от одиночных уведомлений Zabbix: отправитель группирует алерты,
чтобы не спамить, и присылает их пачкой в одном запросе:

    {
      "status": "firing",
      "alerts": [ {...}, {...}, {...} ],
      "groupKey": "{}:{alertname=\"Test\"}",
      ...
    }

Обрабатывать нужно КАЖДЫЙ алерт: у них разные статусы, хосты и строгость,
а решение приходит отдельным элементом массива. Поэтому здесь разбор
батча на независимые уведомления с устойчивыми ключами.

Ключ инцидента строится по отпечатку алерта:
    * fingerprint — если отправитель его прислал (vmalert умеет);
    * иначе alertname + instance + метки, различающие алерты.

Отпечаток постоянен между firing и resolved — это и нужно, чтобы найти
сообщение о проблеме и удалить его при восстановлении.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html import escape
from typing import Any, Dict, List, Optional


def esc(value: object) -> str:
    """
    Экранирует текст для HTML-разметки TrueConf.

    Сырые угловые скобки сервер считает тегом и выбрасывает содержимое —
    проверено на 5.5.8. Поэтому адреса ссылок и значения меток обязаны
    проходить через escape.
    """
    if value is None:
        return ""
    return escape(str(value), quote=True)

# Время в уведомлениях показываем по Москве — так же, как в логах бота
MOSCOW_TZ = timezone(timedelta(hours=3))

# Строгость Prometheus -> канонические имена Zabbix.
# Prometheus не стандартизует значения, поэтому покрываем частые варианты.
SEVERITY_FROM_LABELS = {
    "critical": "High",
    "crit": "High",
    "page": "High",
    "high": "High",
    "error": "Average",
    "average": "Average",
    "major": "Average",
    "warning": "Warning",
    "warn": "Warning",
    "minor": "Warning",
    "info": "Information",
    "information": "Information",
    "notice": "Information",
    "debug": "Not classified",
    "none": "Not classified",
}

# Метки, которые НЕ включаем в отпечаток. Берём минимум: любая метка,
# которая меняется у одного и того же алерта, сломает поиск инцидента.
#
#   severity   — строгость может измениться у того же алерта
#   alertname  — уже входит в отпечаток отдельно
#   instance   — входит отдельно (чтобы не дублировать)
#
# Остальные метки различают алерты и должны быть в отпечатке: например
# «ESB PROXY» для разных service_name — это разные инциденты.
_NON_IDENTITY_LABELS = frozenset({"severity", "alertname", "instance", "host"})

# Порядок сортировки в сводке: тяжёлое сверху
SEVERITY_RANK = {
    "Disaster": 0, "High": 1, "Average": 2, "Warning": 3,
    "Information": 4, "Not classified": 5, "": 6,
}


def _parse_time(value: str) -> Optional[datetime]:
    """Разбирает ISO-время Prometheus. None, если пусто или не разобрать."""
    text = str(value or "").strip()
    if not text:
        return None
    # Prometheus шлёт «2026-12-16T11:30:00.256Z» либо с дробными секундами
    normalized = text.replace("Z", "+00:00")
    # Обрезаем слишком длинную дробную часть: fromisoformat не любит
    match = re.match(r"^(.*T\d{2}:\d{2}:\d{2})(\.\d+)?(.*)$", normalized)
    if match:
        fraction = (match.group(2) or "")[:7]
        normalized = match.group(1) + fraction + match.group(3)
    try:
        return datetime.fromisoformat(normalized)
    except Exception:
        return None


def _short_time(value: str) -> str:
    """Короткое время начала: «16.12 11:30». Пусто, если не разобрать."""
    parsed = _parse_time(value)
    if parsed is None:
        return ""
    return parsed.astimezone(MOSCOW_TZ).strftime("%d.%m %H:%M")


def _duration_text(starts_at: str, ends_at: str, status: str) -> str:
    """
    Длительность алерта.

    Для решения считаем от начала до endsAt, для проблемы — до текущего
    момента. Пустая дата «0001-01-01» означает «ещё не закончился».
    """
    start = _parse_time(starts_at)
    if start is None:
        return ""

    end = _parse_time(ends_at)
    # Prometheus ставит нулевую дату, пока алерт активен
    if end is None or end.year < 1970:
        end = datetime.now(timezone.utc)

    seconds = (end - start).total_seconds()
    if seconds < 0:
        return ""

    minutes = int(seconds // 60)
    if minutes < 1:
        return "меньше минуты"
    if minutes < 60:
        return f"{minutes} мин"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} ч"
    return f"{hours // 24} дн"


@dataclass
class PromAlert:
    """Один алерт из батча, приведённый к общему виду."""

    status: str = ""            # PROBLEM | RESOLVED | ""
    severity: str = ""          # каноническое имя
    alert_name: str = ""
    instance: str = ""
    summary: str = ""
    description: str = ""
    fingerprint: str = ""
    starts_at: str = ""
    ends_at: str = ""
    generator_url: str = ""     # generatorURL — ссылка на график или панель
    external_url: str = ""      # externalURL — корень Alertmanager/Grafana
    labels: Dict[str, str] = field(default_factory=dict)
    annotations: Dict[str, str] = field(default_factory=dict)

    @property
    def title(self) -> str:
        """Короткий заголовок: имя алерта и хост."""
        name = self.alert_name or "Alert"
        if self.instance:
            return f"{name} {self.instance}"
        return name

    @property
    def body(self) -> str:
        """Описание: summary, иначе description."""
        return self.summary or self.description or ""

    @property
    def since(self) -> str:
        """
        Когда алерт начался — в виде «дд.мм чч:мм».

        Prometheus присылает ISO-время. Показываем коротко: полный формат
        занимает место, а в сводке важнее всего сам факт и давность.
        """
        return _short_time(self.starts_at)

    @property
    def duration(self) -> str:
        """Сколько алерт уже длится — «5 мин», «2 ч», «3 дн»."""
        return _duration_text(self.starts_at, self.ends_at, self.status)

    @property
    def extra_labels(self) -> List[str]:
        """Различающие метки, кроме имени и хоста: job, dc, env и прочие."""
        skip = {"alertname", "instance", "host", "severity"}
        return [
            f"{k}={v}" for k, v in self.labels.items()
            if k not in skip and v
        ]

    @property
    def key_labels(self) -> str:
        """
        Самые важные метки для сводки — одной строкой в скобках.

        Без них сводка «DLQ m1-esb-p-mq01» не говорит, какой именно
        сервис шумит: у одного алерта бывает несколько service_name.
        Порядок — от самого информативного к менее: сначала service_name
        и service_type, затем остальные до трёх штук.
        """
        priority = (
            "service_name", "service_type", "container", "pod",
            "queue", "topic", "endpoint", "url",
        )
        # grafana_folder — организационная метка: длинная и в сводке
        # бесполезна, путь к папке ничего не говорит о причине алерта.
        skip = {
            "alertname", "instance", "host", "severity",
            "grafana_folder", "org_id", "orgId", "dashboard",
        }
        chosen = []

        def clip(value: str, size: int = 32) -> str:
            text = str(value)
            return text if len(text) <= size else text[: size - 1] + "…"

        # Сначала приоритетные метки в заданном порядке
        for key in priority:
            value = self.labels.get(key)
            if value:
                chosen.append(f"{key}={clip(value)}")

        # Затем прочие, пока не набралось три
        for key, value in self.labels.items():
            if len(chosen) >= 3:
                break
            if key in skip or key in priority or not value:
                continue
            chosen.append(f"{key}={clip(value)}")

        return ", ".join(chosen[:3])

    @property
    def silence_url(self) -> str:
        """
        Ссылка на создание silence из аннотаций.

        Grafana кладёт её в annotation `silence_url` или `Silence` —
        встречаются оба варианта. Кнопка полезна дежурному: сразу заглушить
        шумный алерт, не разбираясь в панели.
        """
        for key in ("silence_url", "silence", "Silence"):
            value = str(self.annotations.get(key) or "").strip()
            if value:
                return value
        return ""

    @property
    def links(self) -> List[Any]:
        """
        Ссылки сообщения: [(подпись, адрес), …].

        Порядок — от важного к вспомогательному: источник, инструкция,
        заглушка. Пустые пропускаются.
        """
        pairs = [
            ("Source", self.generator_url),
            ("Runbook", str(self.annotations.get("runbook_url") or "").strip()),
            ("Silence", self.silence_url),
            # External — корень Alertmanager или Grafana. Ведёт на общий
            # список алертов, когда ссылки на конкретный график нет.
            ("External", self.external_url),
        ]

        # Одинаковые адреса не дублируем: у Grafana externalURL и
        # generatorURL иногда совпадают, и в строке было бы две ссылки
        # на одно и то же.
        result = []
        seen = set()
        for label, url in pairs:
            value = str(url or "").strip()
            if not value or value in seen:
                continue
            seen.add(value)
            result.append((label, value))
        return result

    @property
    def summary_line(self) -> str:
        """
        Строка для сводки: заголовок и ключевые метки.

        Серию строк «Метки: …» в сводке не выводим — она раздувает
        сообщение. Достаточно важных меток в скобках.
        """
        labels = self.key_labels
        if labels:
            return f"{self.title} ({labels})"
        return self.title




def is_batch(data: Any) -> bool:
    """
    Похоже ли тело запроса на батч Prometheus.

    Alertmanager и vmalert присылают объект с массивом alerts. Grafana
    отправляет просто массив алертов — поддерживаем оба вида.
    Одиночные уведомления Zabbix такого вида не имеют, поэтому форматы
    не путаются.
    """
    if isinstance(data, list):
        return any(isinstance(a, dict) for a in data)

    if not isinstance(data, dict):
        return False

    alerts = data.get("alerts")
    return isinstance(alerts, list) and any(isinstance(a, dict) for a in alerts)


def _severity_from(labels: Dict[str, str], group: Dict[str, str]) -> str:
    """Строгость из меток алерта, затем группы."""
    for source in (labels, group):
        raw = str(source.get("severity") or "").strip().lower()
        if raw:
            if raw in SEVERITY_FROM_LABELS:
                return SEVERITY_FROM_LABELS[raw]
            # Незнакомое значение — сохраняем как есть, но с заглавной
            return raw.capitalize()
    return ""


def _fingerprint(alert: Dict[str, Any], group_key: str) -> str:
    """
    Устойчивый отпечаток алерта.

    Строится из трёх частей:
      1. fingerprint от отправителя (если прислан);
      2. alertname;
      3. различающие метки — все, кроме severity, alertname, instance.

    Почему именно так:

      * Grafana присылает ОДИН fingerprint на группу алертов. Без имени
        и меток они склеивались в один инцидент, и второй перезаписывал
        первый — в истории оставался только последний.

      * Одно имя алерта тоже не различает: «ESB PROXY» для разных
        service_name — это разные инциденты.

      * severity в отпечаток НЕ входит: строгость может измениться у того
        же алерта, и инцидент перестал бы находиться при решении.

    groupKey не входит: он меняется при смене состава группы.
    """
    labels = alert.get("labels") or {}
    name = str(labels.get("alertname") or "").strip()
    instance = str(labels.get("instance") or "").strip()

    # Различающие метки: по ним алерты с одинаковым именем различаются.
    # Пример: «ESB PROXY» для разных service_name — это разные инциденты.
    identity = {
        str(k): str(v)
        for k, v in labels.items()
        if str(k) not in _NON_IDENTITY_LABELS and str(v)
    }
    identity_key = "|".join(f"{k}={v}" for k, v in sorted(identity.items()))

    explicit = str(alert.get("fingerprint") or "").strip()
    if explicit:
        # Отпечаток от отправителя дополняем именем и различающими метками:
        # Grafana присылает один fingerprint на группу алертов, и они
        # склеивались в один инцидент — второй перезаписывал первый.
        parts = [explicit]
        if name:
            parts.append(name)
        if identity_key:
            parts.append(identity_key)
        return "|".join(parts)

    if name or instance:
        parts = []
        if name:
            parts.append(name)
        if instance:
            parts.append(f"instance={instance}")
        if identity_key:
            parts.append(identity_key)
        return "|".join(parts)

    # Последний вариант: все стабильные метки, кроме меняющихся
    identity = {
        str(k): str(v)
        for k, v in labels.items()
        if str(k) not in _NON_IDENTITY_LABELS
    }
    if identity:
        raw = json.dumps(identity, sort_keys=True, ensure_ascii=False)
        return hashlib.sha1(raw.encode("utf-8", "ignore")).hexdigest()[:16]

    # Совсем без меток: опираемся на описание
    summary = str((alert.get("annotations") or {}).get("summary") or "")
    raw = summary or group_key or "alert"
    return hashlib.sha1(raw.encode("utf-8", "ignore")).hexdigest()[:16]


def _normalize_status(raw: str) -> str:
    """firing -> PROBLEM, resolved -> RESOLVED."""
    value = str(raw or "").strip().lower()
    if value in ("firing", "problem", "alert", "active"):
        return "PROBLEM"
    if value in ("resolved", "ok", "recovery", "inactive"):
        return "RESOLVED"
    return ""


def parse_batch(data: Dict[str, Any]) -> List[PromAlert]:
    """
    Разбирает батч на список алертов.

    Статус берётся у алерта, а если его нет — у всей группы. Так vmalert
    может прислать группу «resolved», где у каждого элемента статус тоже
    resolved, но встречается и обратное.
    """
    if not is_batch(data):
        return []

    # Grafana присылает массив: обёртки с общими метками нет
    if isinstance(data, list):
        raw_alerts = data
        group_status = ""
        group_labels: Dict[str, str] = {}
        group_key = ""
        group_external = ""
    else:
        raw_alerts = data.get("alerts") or []
        group_status = _normalize_status(data.get("status", ""))
        group_labels = {
            str(k): str(v) for k, v in (data.get("commonLabels") or {}).items()
        }
        group_key = str(data.get("groupKey") or "")
        # externalURL — корень Alertmanager: оттуда открываются все алерты
        group_external = str(data.get("externalURL") or "").strip()

    result: List[PromAlert] = []

    for raw in raw_alerts:
        if not isinstance(raw, dict):
            continue

        labels = {
            str(k): str(v) for k, v in (raw.get("labels") or {}).items()
        }
        annotations = {
            str(k): str(v) for k, v in (raw.get("annotations") or {}).items()
        }

        # Статус элемента важнее группового
        status = _normalize_status(raw.get("status", "")) or group_status

        result.append(PromAlert(
            status=status,
            severity=_severity_from(labels, group_labels),
            alert_name=labels.get("alertname", ""),
            instance=labels.get("instance", "") or labels.get("host", ""),
            summary=annotations.get("summary", ""),
            description=annotations.get("description", ""),
            fingerprint=_fingerprint(raw, group_key),
            starts_at=str(raw.get("startsAt") or ""),
            ends_at=str(raw.get("endsAt") or ""),
            generator_url=str(raw.get("generatorURL") or ""),
            # externalURL приходит на уровне группы, не алерта
            external_url=group_external,
            labels=labels,
            annotations=annotations,
        ))

    return result


def alert_text(alert: PromAlert, icon_prefix: str = "") -> str:
    """
    Текст отдельного сообщения об алерте.

    Формат близок к прежним уведомлениям: заголовок, описание, строгость.
    Переводы строк даём через <br>: TrueConf рисует перенос только так,
    символ \n в сообщении остаётся невидимым.
    """
    status_mark = "❌ Проблема" if alert.status == "PROBLEM" else "✅ Решено"
    prefix = f"{icon_prefix} " if icon_prefix else ""

    # Жирным выделяем только имя алерта: вся строка целиком выглядела
    # слишком тяжёлой в клиенте TrueConf.
    lines = [f"{prefix}{status_mark} <b>{alert.title}</b>".strip()]
    if alert.body:
        lines.append(alert.body)
    if alert.severity:
        lines.append(f"Строгость: {alert.severity}")

    # Давность: для проблемы — сколько уже длится, для решения — итог
    duration = alert.duration
    if duration:
        if alert.status == "PROBLEM":
            lines.append(f"Длится: {duration}")
        else:
            lines.append(f"Длительность: {duration}")

    # Прочие метки: job, dc, env — помогают понять, откуда алерт
    extra = alert.extra_labels
    if extra:
        lines.append("Метки: " + ", ".join(extra))

    # Ссылки — одной строкой через разделитель: каждая на своём месте
    # занимала строку целиком, хотя текста в ней два слова.
    links = alert.links
    if links:
        lines.append(" · ".join(
            f'<a href="{esc(url)}">{esc(label)}</a>'
            for label, url in links
        ))

    return "<br>".join(lines)


def group_summary(
    alerts: List[PromAlert],
    limit: int = 4000,
    title: str = "",
    channel: str = "",
) -> str:
    """
    Сводка по батчу одним сообщением.

    Проблемы и решения считаются отдельно; строки сортируются по строгости,
    чтобы тяжёлое было сверху. Длинный список обрезается с указанием,
    сколько ещё не показано.

    title — готовый заголовок; channel — имя канала, из которого
    собирается заголовок «Сводка <канал>», если title не задан.
    """
    firing = [a for a in alerts if a.status == "PROBLEM"]
    resolved = [a for a in alerts if a.status == "RESOLVED"]

    # Сортируем: тяжёлые сверху, внутри — по имени
    firing.sort(key=lambda a: (SEVERITY_RANK.get(a.severity, 6), a.alert_name))
    resolved.sort(key=lambda a: (SEVERITY_RANK.get(a.severity, 6), a.alert_name))

    # Заголовок несёт имя канала: «Сводка <канал>». Так видно, к какому
    # потоку относится сводка, не открывая настройки.
    if title:
        header = title
    elif channel:
        header = f"Сводка {channel}"
    else:
        header = "Сводка алертов"
    headline = f"📊 <b>{header}</b>"
    counts = []
    if firing:
        counts.append(f"проблем: {len(firing)}")
    if resolved:
        counts.append(f"решено: {len(resolved)}")
    if counts:
        headline += " — " + ", ".join(counts)

    # Одна иконка на строку: статус важнее строгости, а три значка
    # подряд мешают читать. Строгость остаётся текстом.
    rows: List[str] = []
    for alert in firing + resolved:
        mark = "❌" if alert.status == "PROBLEM" else "✅"
        sev = f"<b>{alert.severity}:</b> " if alert.severity else ""
        # Ключевые метки в скобках: без них «DLQ srv:8161» не говорит,
        # какой именно сервис шумит — у алерта бывает несколько service_name.
        # getattr — чтобы сводка работала и с упрощёнными объектами в тестах.
        title = getattr(alert, "summary_line", None) or getattr(alert, "title", "Alert")
        rows.append(f"{mark} {sev}{title}")

    # TrueConf рисует перенос строки только через <br>: символ \n в тексте
    # остаётся невидимым и всё слипается в одну строку.
    # Ссылки для сводки: берём у первого алерта, у кого они есть.
    # В батче они обычно ведут на одну панель, дублировать незачем.
    summary_links: List[Any] = []
    for alert in firing + resolved:
        # getattr — сводка должна работать и с упрощёнными объектами
        candidate = getattr(alert, "links", None) or []
        if candidate:
            summary_links = candidate
            break

    def render(shown: int, hidden: int) -> str:
        # Без пустой строки после заголовка: лишний отступ отрывает
        # заголовок от списка, а при одном алерте выглядит раздуто.
        parts = [headline]
        parts.extend(rows[:shown])
        if hidden > 0:
            parts.append(f"… и ещё {hidden}")
        if summary_links:
            parts.append(" · ".join(
                f'<a href="{esc(url)}">{esc(label)}</a>'
                for label, url in summary_links
            ))
        return "<br>".join(parts)

    total = len(rows)
    shown = total
    hidden = 0

    # Бинарный поиск максимального числа строк, влезающих в лимит
    if len(render(total, 0)) > limit:
        low, high = 0, total
        while low < high:
            mid = (low + high + 1) // 2
            if len(render(mid, total - mid)) <= limit:
                low = mid
            else:
                high = mid - 1
        shown = low
        hidden = total - shown

        # Даже заголовок не влезает — режем жёстко
        text = render(shown, hidden)
        if len(text) > limit:
            return text[: limit - 1] + "…"

    return render(shown, hidden)
