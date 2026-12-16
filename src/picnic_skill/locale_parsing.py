import re
from decimal import Decimal, InvalidOperation
from functools import lru_cache


_BASE_UNIT_DEFINITIONS = {
    "ml": ("volume", Decimal("1")),
    "cl": ("volume", Decimal("10")),
    "l": ("volume", Decimal("1000")),
    "mg": ("mass", Decimal("1")),
    "g": ("mass", Decimal("1000")),
    "kg": ("mass", Decimal("1000000")),
}
_BASE_CANONICAL_UNITS = {unit: unit for unit in _BASE_UNIT_DEFINITIONS}

_FRENCH_ADD_PRODUCT_PREFIX = re.compile(
    r"^\s*(?:ajoute(?:r)?(?:\s+moi)?|je veux)\s+", re.IGNORECASE
)
_FRENCH_ADD_PRODUCT_SUFFIX = re.compile(
    r"\s+(?:aux courses|à la liste de courses?(?:\s+picnic)?)\s*$",
    re.IGNORECASE,
)


def _spoken_phrase_pattern(phrases):
    alternatives = (
        r"(?:\s+|-)".join(re.escape(part) for part in phrase.split())
        for phrase in sorted(phrases, key=len, reverse=True)
    )
    return "|".join(alternatives)


class LocaleParser:
    quantity_words = {}
    measure_words = {}
    unit_definitions = _BASE_UNIT_DEFINITIONS
    canonical_units = _BASE_CANONICAL_UNITS
    percentage_tokens = {}

    @property
    def quantity_token_pattern(self):
        words = "|".join(
            re.escape(word)
            for word in sorted(self.quantity_words, key=len, reverse=True)
        )
        return r"\d+" if not words else rf"\d+|{words}"

    @property
    def measure_amount_pattern(self):
        words = "|".join(
            r"(?:\s+|-)".join(re.escape(part) for part in word.split())
            for word in sorted(self.measure_words, key=len, reverse=True)
        )
        numeric = r"\d+(?:[.,]\d+)?"
        return numeric if not words else rf"{numeric}|{words}"

    @property
    def unit_pattern(self):
        return "|".join(
            re.escape(unit)
            for unit in sorted(self.unit_definitions, key=len, reverse=True)
        )

    @property
    def measure_pattern(self):
        return (
            rf"(?P<amount>{self.measure_amount_pattern})"
            rf"\s*(?P<unit>{self.unit_pattern})\b"
        )

    def normalize_quantity(self, value):
        if not isinstance(value, str):
            return value
        return self.quantity_words.get(value.casefold(), value)

    @classmethod
    @lru_cache(maxsize=None)
    def _percentage_normalizer(cls):
        parser = cls()
        sign_tokens = {
            " ".join(token.casefold().replace("-", " ").split()): symbol
            for symbol in ("+", "-")
            for token in cls.percentage_tokens.get(symbol, ())
        }
        percent_tokens = cls.percentage_tokens.get("%", ())
        if not sign_tokens or not percent_tokens:
            return None, {}

        sign_pattern = _spoken_phrase_pattern(sign_tokens)
        percent_pattern = _spoken_phrase_pattern(percent_tokens)
        percentage = re.compile(
            rf"(?<!\w)(?P<sign>{sign_pattern})\s+"
            rf"(?P<amount>{parser.measure_amount_pattern})\s*"
            rf"(?P<unit>{percent_pattern}|%)"
            r"(?!\w)",
            re.IGNORECASE,
        )
        return percentage, sign_tokens

    def normalize_product_query(self, value):
        percentage, sign_tokens = self._percentage_normalizer()
        if percentage is None:
            return value

        def replace_percentage(match):
            sign = " ".join(
                match.group("sign").casefold().replace("-", " ").split()
            )
            amount = self.normalize_measure_number(match.group("amount"))
            amount = amount.replace(",", ".")
            return f"{sign_tokens[sign]}{amount}%"

        return percentage.sub(replace_percentage, value)

    def normalize_measure_number(self, amount):
        return amount

    def format_measure_for_search(self, amount, unit):
        normalized_amount = self.normalize_measure_number(amount).replace(",", ".")
        normalized_unit = self.canonical_units.get(unit.casefold(), unit.casefold())
        return f"{normalized_amount}{normalized_unit}"

    def to_base_measure(self, amount, unit):
        if not isinstance(amount, str) or len(amount) > 24:
            return None
        amount = self.normalize_measure_number(amount)
        try:
            value = Decimal(amount.replace(",", "."))
        except (InvalidOperation, AttributeError):
            return None
        unit_definition = self.unit_definitions.get(unit.casefold())
        if unit_definition is None:
            return None
        dimension, multiplier = unit_definition
        return dimension, value * multiplier


class FrenchLocaleParser(LocaleParser):
    percentage_tokens = {
        "+": ("positif", "positive", "positifs", "positives", "plus"),
        "-": (
            "négatif",
            "négative",
            "négatifs",
            "négatives",
            "negatif",
            "negative",
            "moins",
        ),
        "%": ("pourcent", "pourcents", "pour cent", "pourcentage", "pourcentages"),
    }
    quantity_words = {
        "un": "1",
        "une": "1",
        "deux": "2",
        "trois": "3",
        "quatre": "4",
        "cinq": "5",
        "six": "6",
        "sept": "7",
        "huit": "8",
        "neuf": "9",
        "dix": "10",
        "onze": "11",
        "douze": "12",
        "treize": "13",
        "quatorze": "14",
        "quinze": "15",
        "seize": "16",
        "dix-sept": "17",
        "dix-huit": "18",
        "dix-neuf": "19",
        "vingt": "20",
    }
    measure_words = {
        **quantity_words,
        "vingt cinq": "25",
        "trente": "30",
        "quarante": "40",
        "cinquante": "50",
        "soixante": "60",
        "cent": "100",
        "cent cinquante": "150",
        "deux cent": "200",
        "deux cents": "200",
        "deux cent cinquante": "250",
        "trois cent": "300",
        "trois cents": "300",
        "trois cent cinquante": "350",
        "quatre cent": "400",
        "quatre cents": "400",
        "quatre cent cinquante": "450",
        "cinq cent": "500",
        "cinq cents": "500",
        "six cent": "600",
        "six cents": "600",
        "sept cent": "700",
        "sept cents": "700",
        "huit cent": "800",
        "huit cents": "800",
    }
    unit_definitions = {
        **_BASE_UNIT_DEFINITIONS,
        "millilitre": ("volume", Decimal("1")),
        "millilitres": ("volume", Decimal("1")),
        "centilitre": ("volume", Decimal("10")),
        "centilitres": ("volume", Decimal("10")),
        "litre": ("volume", Decimal("1000")),
        "litres": ("volume", Decimal("1000")),
        "milligramme": ("mass", Decimal("1")),
        "milligrammes": ("mass", Decimal("1")),
        "gramme": ("mass", Decimal("1000")),
        "grammes": ("mass", Decimal("1000")),
        "kilogramme": ("mass", Decimal("1000000")),
        "kilogrammes": ("mass", Decimal("1000000")),
    }
    canonical_units = {
        **_BASE_CANONICAL_UNITS,
        "millilitre": "ml",
        "millilitres": "ml",
        "centilitre": "cl",
        "centilitres": "cl",
        "litre": "l",
        "litres": "l",
        "milligramme": "mg",
        "milligrammes": "mg",
        "gramme": "g",
        "grammes": "g",
        "kilogramme": "kg",
        "kilogrammes": "kg",
    }

    def normalize_measure_number(self, amount):
        normalized_amount = " ".join(amount.casefold().replace("-", " ").split())
        return self.measure_words.get(
            normalized_amount, self.measure_words.get(amount.casefold(), amount)
        )

    def normalize_product_query(self, value):
        value = _FRENCH_ADD_PRODUCT_SUFFIX.sub("", value)
        value = _FRENCH_ADD_PRODUCT_PREFIX.sub("", value).strip()
        return super().normalize_product_query(value)


def get_locale_parser(locale):
    normalized_locale = (
        locale.casefold().replace("_", "-")
        if isinstance(locale, str)
        else "fr-fr"
    )
    if normalized_locale == "fr-fr":
        return FrenchLocaleParser()
    return LocaleParser()
