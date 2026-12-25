"""Parse selected numeric expressions without inferring their business meaning."""
import re
import unicodedata
from decimal import Decimal


_WORDS = {
    word: value
    for value, spellings in enumerate((
        "zero ноль нуля", "one один одна одно одну одного", "two два две двух",
        "three три трех", "four четыре четырех", "five пять пяти", "six шесть шести",
        "seven семь семи", "eight восемь восьми", "nine девять девяти", "ten десять десяти",
        "eleven одиннадцать", "twelve двенадцать", "thirteen тринадцать", "fourteen четырнадцать",
        "fifteen пятнадцать", "sixteen шестнадцать", "seventeen семнадцать",
        "eighteen восемнадцать", "nineteen девятнадцать",
    ))
    for word in spellings.split()
}
_TENS = {
    word: value
    for value, spellings in (
        (20, "twenty двадцать двадцати"), (30, "thirty тридцать тридцати"),
        (40, "forty сорок сорока"), (50, "fifty пятьдесят"),
        (60, "sixty шестьдесят"), (70, "seventy семьдесят"),
        (80, "eighty восемьдесят"), (90, "ninety девяносто"),
    )
    for word in spellings.split()
}
_SCALE = {
    "тыс": 1000, "тысяча": 1000, "тысячи": 1000, "тысяч": 1000,
    "thousand": 1000, "k": 1000, "млн": 1000000, "миллион": 1000000,
    "миллиона": 1000000, "миллионов": 1000000, "million": 1000000,
}
_CURRENCIES = {
    "₽": "₽", "руб": "₽", "рубль": "₽", "рубля": "₽", "рублей": "₽",
    "rub": "₽", "rubles": "₽", "usd": "USD", "us$": "USD", "$": "USD",
    "доллар": "USD", "доллара": "USD", "долларов": "USD",
    "eur": "EUR", "€": "EUR", "евро": "EUR", "euros": "EUR",
    "gbp": "GBP", "£": "GBP", "фунт": "GBP", "фунта": "GBP", "фунтов": "GBP",
    "kzt": "KZT", "₸": "KZT", "тенге": "KZT",
    "byn": "BYN", "br": "BYN", "бел. руб": "BYN", "белорусских рублей": "BYN",
    "aed": "AED", "د.إ": "AED", "дирхамов оаэ": "AED",
}
_CURRENCY = "|".join(re.escape(unit) for unit in sorted(_CURRENCIES, key=len, reverse=True))
_DENOMINATION = re.compile(rf"(?<![^\W\d_])(?:{_CURRENCY})(?![^\W\d_])")


def currency_mentions(text, *, beside_number=False):
    """Recognize even unparsed units for conflict checks, never infer an amount."""
    text = _normalized(text)
    return {
        _CURRENCIES[m[0]] for m in _DENOMINATION.finditer(text)
        if not beside_number or re.search(r"\d ?$", text[max(0, m.start()-2):m.start()])
        or re.match(r" ?\d", text[m.end():m.end()+2])
    }


_QUALIFIER = r"(?:не более|не больше|максимум|до|at most|up to|max(?:imum)?|no more than) "
_WEEK = r"(?:в неделю|каждую неделю|еженедельно|/\s*нед\.?|(?:per|a|each) week|/\s*week|weekly)"
_WEEK_ADJECTIVE = re.compile(
    r"\b([0-9]{1,3})[-‐‑]недельн(?:ый|ая|ое|ые|ого|ой|ому|ым|ую|ых|ыми|ом)\b", re.I,
)
_CHANNEL_ADJECTIVE = re.compile(
    r"(?:(одно|двух|трех|четырех|пяти|шести|семи|восьми|девяти|десяти)|([0-9]{1,2})[-‐‑])"
    r"канальн(?:ый|ая|ое|ые|ого|ой|ому|ым|ую|ых|ыми|ом)"
)
_UNITS = {
    "weekly_hours": rf"(?:(?:час(?:а|ах|ов)?|ч\.?)\s*(?:специалиста\s+)?|(?:hours?|hrs?\.?|h)\s*){_WEEK}",
    "booking_capacity": r"(?:(?:свободных |дополнительных )?(?:окон|окна|окно|мест|места|место|слот(?:а|ов)?)|(?:available |free )?(?:appointment )?slots?)",
    "weekly_visits": rf"(?:выезд(?:а|ов)?(?: на замер)?|(?:on-site )?(?:visits?|trips?))\s*{_WEEK}",
    "calendar_weeks": r"(?:недел(?:ю|я|и|ь)|weeks?)",
    "pilot_weeks": r"(?:недел(?:ю|я|и|ь)|weeks?)",
    "pilot_channels": r"(?:канал(?:а|ов)?|channels?)",
}


_NO_PAID_BUDGET = re.compile(
    r"(?:платного бюджета нет|нет платного бюджета|бюджета на платн(?:ое продвижение|ую рекламу) нет"
    r"|без (?:платной рекламы|платного бюджета)|(?:no|zero) (?:paid|advertising|ad) budget)"
)


def _normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().replace("ё", "е").split())


def _number(text):
    text = text.strip().rstrip(".")
    if re.fullmatch(r"[0-9]{1,9}(?:[.,][0-9]{1,2})?", text):
        return Decimal(text.replace(",", "."))
    if re.fullmatch(r"[0-9]{1,3}(?: [0-9]{3}){1,2}(?:[.,][0-9]{1,2})?", text):
        return Decimal(text.replace(" ", "").replace(",", "."))
    if re.fullmatch(r"[0-9]{1,3}(?:,[0-9]{3}){1,2}(?:\.[0-9]{1,2})?", text):
        return Decimal(text.replace(",", ""))
    if match := re.fullmatch(r"(.+?)\s*([a-zа-я]+)", text):
        if scale := _SCALE.get(match[2]):
            coefficient = _number(match[1]) if match[1] not in _SCALE else None
            if coefficient is not None and coefficient < scale:
                return coefficient * scale
    if text in _WORDS:
        return Decimal(_WORDS[text])
    if text in _TENS:
        return Decimal(_TENS[text])
    tens, *ones = re.split("[ -]", text)
    if tens in _TENS and len(ones) == 1 and 1 <= _WORDS.get(ones[0], 0) <= 9:
        return Decimal(_TENS[tens] + _WORDS[ones[0]])
    return None


def calendar_number(text):
    return _number(_normalized(text))


def week_adjective_values(text):
    return {int(match[1]) for match in _WEEK_ADJECTIVE.finditer(text)}


def _budget_amount(text):
    # Keep grouped monetary notation out of durations, head counts and other units.
    # A single dot followed by three digits could also be sub-cent precision.
    if re.fullmatch(r"[1-9][0-9]{0,2}(?:\.[0-9]{3}){1,2},[0-9]{1,2}|[1-9][0-9]{0,2}(?:\.[0-9]{3}){2}", text):
        text = text.replace(".", "")
    elif re.fullmatch(r"[1-9][0-9]{0,2}(?:['’][0-9]{3}){1,2}(?:[.,][0-9]{1,2})?", text):
        text = re.sub("['’]", "", text)
    elif re.match(r"0,[0-9]{3}", text):
        return None
    return _number(text)


def parse_resource_quantity(field, quote):
    text = re.sub(rf"^{_QUALIFIER}", "", _normalized(quote)).strip()
    if field in {"calendar_weeks", "pilot_weeks"} and (adjective := _WEEK_ADJECTIVE.fullmatch(text)):
        weeks = int(adjective[1])
        return weeks if 1 <= weeks <= (12 if field == "calendar_weeks" else 52) else None
    if field == "pilot_channels" and (adjective := _CHANNEL_ADJECTIVE.fullmatch(text)):
        count = _number(adjective[1] or adjective[2])
        return int(count) if count is not None and 1 <= count <= 99 else None
    if field == "budget":
        if _NO_PAID_BUDGET.fullmatch(text.rstrip(".")):
            return Decimal(0), None
        match = re.fullmatch(rf"(.+?)\s*({_CURRENCY})\.?", text)
        if match:
            amount, unit = match.groups()
        else:
            match = re.fullmatch(rf"({_CURRENCY})(?:\.(?=\s))?\s*(.+)", text)
            if not match:
                return None
            unit, amount = match.groups()
        value = _budget_amount(amount)
        if value is not None and 0 <= value <= 999999999 and value == value.quantize(Decimal("0.01")):
            return value, _CURRENCIES[unit]
        return None
    match = re.fullmatch(rf"(.+?)(?:\s+|(?<=[0-9])){_UNITS[field]}", text)
    if not match:
        return None
    value = _number(match[1])
    maximum = {"weekly_hours": 168, "booking_capacity": 999, "weekly_visits": 99,
               "calendar_weeks": 12, "pilot_weeks": 52, "pilot_channels": 99}[field]
    minimum = 1 if field in {"calendar_weeks", "pilot_weeks", "pilot_channels"} else 0
    if value is None or not minimum <= value <= maximum:
        return None
    if field == "weekly_hours":
        return value if value == value.quantize(Decimal("0.01")) else None
    return int(value) if value == value.to_integral_value() else None


_PRICE = re.compile(
    r"(?<![\w.,])(?:[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3}){1,2}|[0-9]{1,9})(?:[.,][0-9]{1,2})?"
    r"\s*(?:₽|€|(?:руб(?:лей|ля|ль)?|rub|usd|eur|евро)\b)", re.I)
_PRICE_PREFIX = re.compile(r"\b(?:цена|стоимость|price|за|for)\s*[:—-]?\s*$", re.I)
_SPEND_CONTEXT = re.compile(
    r"\b(?:бюджет\w*|реклам(?:а|ы|е|у|ой)|расход\w*|затрат\w*|продвижени\w*|размещени\w*|"
    r"budget|ad spend|advertising|expenses?|campaign|promotion)\b", re.I)


def item_count(word):
    """Only a standalone positive integer or recognized cardinal."""
    value = _number(_normalized(word))
    return int(value) if value is not None and value > 0 and value == value.to_integral_value() else None


def standalone_price(text):
    """Match only a complete price label, never a second assertion beside it."""
    amount = re.sub(r"^(?:цена|стоимость|price)\s*[:—-]?\s*", "", text.strip().rstrip(".!"), flags=re.I)
    return quoted_prices(amount) if _PRICE.fullmatch(amount) else set()


def quoted_prices(text, *, explicit=False):
    """Match literal offer prices without promoting an unrelated budget into ad copy."""
    values = set()
    for match in _PRICE.finditer(text):
        if explicit:
            prefix = _PRICE_PREFIX.search(text[:match.start()])
            if not prefix:
                continue
            clause = re.split(r"[.!?;\n]", text[:prefix.start()])[-1]
            # A preceding spend label owns its amount, but not a separately
            # labelled price after that amount.
            if _SPEND_CONTEXT.search(clause) and not _PRICE.search(clause):
                continue
        if price := parse_resource_quantity("budget", match[0]):
            values.add(f"{price[0]:.2f} {price[1]}")
    return values
