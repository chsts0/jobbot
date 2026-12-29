"""Фильтрация постов: подходит ли вакансия, её балл, контакты, язык."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

USERNAME_RE = re.compile(r"(?<![\w@/.])@([A-Za-z][A-Za-z0-9_]{3,31})\b")
TME_RE = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me)/([A-Za-z][A-Za-z0-9_]{3,31})(?![\w/])", re.I)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
URL_RE = re.compile(r"https?://[^\s)>\]]+", re.I)

# Служебные ники, которым писать бессмысленно
TARGET_ROLE_RE = re.compile(r"(?:product\s+designer|продуктов\w*\s+дизайнер|(?:ux|ui)\s*[/&-]\s*(?:ui|ux)|(?:ux|ui)\s*[- ]?дизайнер|(?:ux|ui)\s+designer|в[еэ]б[- ]?дизайнер|web\s*[- ]?designer)", re.I)
CONTACT_CUE_RE = re.compile(r"отклик|контакт|пишите|писать|напишите|написать|присылайте|отправляйте|связ[ьиь]|резюме|телеграм|\btg\b|\bdm\b|apply|send\s+(?:your\s+)?(?:cv|resume|portfolio)|recruiter|contact|reach\s+out", re.I)
PROMO_CUE_RE = re.compile(r"реклам|админ|разместить\s+(?:ваканси|резюме)|публикаци|подпиш|наш\s+канал|предложить\s+новост|advertis|post\s+(?:a\s+)?job|subscribe|our\s+channel", re.I)
SOFT_STOP_TOKENS = {"ozon", "моушн", "motion", r"\b3d\b"}

IGNORED_USERNAMES = {"joinchat", "addlist", "share", "proxy", "gmail", "yandex", "mail"}


@dataclass
class Verdict:
    ok: bool
    score: int = 0
    reason: str = ""
    hits: list[str] = field(default_factory=list)


@dataclass
class Contacts:
    telegram: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)

    @property
    def primary_tg(self) -> str | None:
        """Первый явный контакт из текста. Боты (…bot) не подходят — отклик через бота делается руками."""
        for name in self.telegram:
            if not name.lower().endswith("bot"):
                return name
        return None


class VacancyFilter:
    def __init__(self, keywords: dict):
        flags = re.I | re.U
        self.must = [re.compile(p, flags) for p in keywords.get("must", [])]
        self.stop = [re.compile(p, flags) for p in keywords.get("stop", [])]
        self.plus = [(re.compile(p, flags), int(w)) for p, w in (keywords.get("plus") or {}).items()]
        self.minus = [(re.compile(p, flags), int(w)) for p, w in (keywords.get("minus") or {}).items()]

    def check(self, text: str) -> Verdict:
        if not text or len(text) < 60:
            return Verdict(False, reason="слишком короткий")
        target = bool(TARGET_ROLE_RE.search("\n".join(text.splitlines()[:5])))
        for rx in self.stop:
            m = rx.search(text)
            if m and not (target and rx.pattern in SOFT_STOP_TOKENS):
                return Verdict(False, reason=f"стоп-слово: {m.group(0)}")
        if not any(rx.search(text) for rx in self.must):
            return Verdict(False, reason="нет ключевых слов")
        score, hits = 0, []
        for rx, w in self.plus:
            m = rx.search(text)
            if m:
                score += w
                hits.append(f"+{w} {m.group(0).lower()}")
        if target:
            score = max(3, score)
        for rx, w in self.minus:
            m = rx.search(text)
            if m:
                score -= w
                hits.append(f"−{w} {m.group(0).lower()}")
        return Verdict(True, score=score, hits=hits)


def extract_contacts(text: str, own_username: str | None = None,
                     entity_urls: list[str] | None = None,
                     excluded_usernames: list[str] | None = None) -> Contacts:
    """Достаёт @ники, ссылки t.me, почты и прочие ссылки из поста.

    entity_urls — ссылки, спрятанные под текстом (MessageEntityTextUrl), их тоже проверяем.
    """
    own = (own_username or "").lower()
    excluded = {name.lower().lstrip("@") for name in (excluded_usernames or [])}
    blob = text + "\n" + "\n".join(entity_urls or [])
    tg: list[str] = []

    def add(name: str) -> None:
        low = name.lower()
        if low == own or low in excluded or low in IGNORED_USERNAMES or low in (x.lower() for x in tg):
            return
        tg.append(name)

    emails = []
    for m in EMAIL_RE.finditer(blob):
        e = m.group(0).rstrip(".")
        if e not in emails:
            emails.append(e)

    # Only explicit applicant-facing contact lines, never an arbitrary mention or link.
    # An anchor's text is retained by the public channel reader for hidden "Apply" URLs.
    lines = text.splitlines() + (entity_urls or [])
    previous_cue = False
    for line in lines:
        if PROMO_CUE_RE.search(line):
            previous_cue = False
            continue
        cue = bool(CONTACT_CUE_RE.search(line))
        if cue or previous_cue:
            for m in TME_RE.finditer(line):
                add(m.group(1))
            spans = [m.span() for m in EMAIL_RE.finditer(line)]
            for m in USERNAME_RE.finditer(line):
                if not any(s <= m.start() < e for s, e in spans):
                    add(m.group(1))
        previous_cue = cue and not (TME_RE.search(line) or USERNAME_RE.search(line))
    # A multi-vacancy roundup or ambiguous two personal contacts is unsafe to route.
    people = [name for name in tg if not name.lower().endswith("bot")]
    if len(people) > 1:
        tg = [name for name in tg if name.lower().endswith("bot")]

    urls = []
    for m in URL_RE.finditer(blob):
        u = m.group(0).rstrip(".,;")
        if TME_RE.match(u):
            continue
        if u not in urls:
            urls.append(u)
    return Contacts(telegram=tg, emails=emails, urls=urls)


def detect_lang(text: str) -> str:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return "ru"
    cyr = sum(1 for c in letters if "а" <= c.lower() <= "я" or c.lower() == "ё")
    return "ru" if cyr / len(letters) > 0.3 else "en"


def fingerprint(text: str) -> str:
    """Отпечаток вакансии — чтобы одна и та же вакансия из разных каналов пришла один раз."""
    norm = re.sub(r"https?://\S+|\S*@\S+|t\.me/\S+", " ", text.lower())
    norm = re.sub(r"[^\w]+", " ", norm)
    norm = re.sub(r"\s+", " ", norm).strip()[:400]
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()


def classify(text: str) -> str:
    """Грубый тип вакансии — для выбора шаблона письма."""
    t = text.lower()
    if re.search(r"лендинг|landing|брендинг|brand|айдентик|логотип|сайт под ключ|tilda|тильд", t) and not re.search(
            r"product designer|продуктов\w* дизайнер", t):
        return "brand_landing"
    return "product"
