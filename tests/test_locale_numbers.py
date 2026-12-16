from decimal import Decimal

from picnic_skill.locale_numbers import (
    FrenchLocaleNumberParser,
    LocaleNumberParser,
    get_locale_number_parser,
)


def test_fr_fr_selects_french_number_parser():
    parser = get_locale_number_parser("fr-FR")

    assert isinstance(parser, FrenchLocaleNumberParser)
    assert parser.normalize_quantity("six") == "6"
    assert parser.to_base_measure("huit cents", "cl") == (
        "volume",
        Decimal("8000"),
    )
    assert parser.to_base_measure("dix-sept", "cl") == (
        "volume",
        Decimal("170"),
    )


def test_other_locales_use_numeric_parser_without_french_word_conversions():
    parser = get_locale_number_parser("en-US")

    assert type(parser) is LocaleNumberParser
    assert parser.normalize_quantity("six") == "six"
    assert parser.to_base_measure("fifty", "cl") is None
    assert parser.to_base_measure("50", "cl") == ("volume", Decimal("500"))


def test_missing_locale_keeps_fr_fr_default_for_existing_callers():
    assert isinstance(get_locale_number_parser(None), FrenchLocaleNumberParser)
