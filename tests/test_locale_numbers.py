from decimal import Decimal

import pytest

from picnic_skill.locale_parsing import (
    FrenchLocaleParser,
    LocaleParser,
    get_locale_parser,
)


def test_fr_fr_selects_french_number_parser():
    parser = get_locale_parser("fr-FR")

    assert isinstance(parser, FrenchLocaleParser)
    assert parser.normalize_quantity("six") == "6"
    assert parser.to_base_measure("huit cents", "cl") == (
        "volume",
        Decimal("8000"),
    )
    assert parser.to_base_measure("dix-sept", "cl") == (
        "volume",
        Decimal("170"),
    )
    assert parser.format_measure_for_search("cinq cents", "grammes") == "500g"


def test_other_locales_use_numeric_parser_without_french_word_conversions():
    parser = get_locale_parser("en-US")

    assert type(parser) is LocaleParser
    assert parser.normalize_quantity("six") == "six"
    assert parser.to_base_measure("fifty", "cl") is None
    assert parser.to_base_measure("50", "cl") == ("volume", Decimal("500"))


def test_missing_locale_keeps_fr_fr_default_for_existing_callers():
    assert isinstance(get_locale_parser(None), FrenchLocaleParser)


def test_french_parser_removes_skill_command_prefix_and_suffix():
    parser = get_locale_parser("fr-FR")

    assert parser.normalize_product_query(
        "Ajoute moi un pack de six bouteilles de lait cinquante cl aux courses"
    ) == "un pack de six bouteilles de lait cinquante cl"


@pytest.mark.parametrize(
    ("spoken_discount", "expected"),
    [
        ("négatif vingt cinq pourcents", "-25%"),
        ("négatif vingt-cinq pour cent", "-25%"),
        ("moins 25 pour cent", "-25%"),
        ("positif vingt cinq pourcents", "+25%"),
        ("plus vingt-cinq pourcentage", "+25%"),
        ("positif 25%", "+25%"),
    ],
)
def test_french_parser_normalizes_signed_percentages(spoken_discount, expected):
    parser = get_locale_parser("fr-FR")

    assert parser.normalize_product_query(
        f"blanc de poulet {spoken_discount}"
    ) == f"blanc de poulet {expected}"


def test_other_locale_parser_does_not_remove_french_command_words():
    parser = get_locale_parser("en-US")

    assert parser.normalize_product_query("ajoute un pack de lait") == (
        "ajoute un pack de lait"
    )
    assert parser.normalize_product_query(
        "blanc de poulet négatif vingt cinq pourcents"
    ) == "blanc de poulet négatif vingt cinq pourcents"
