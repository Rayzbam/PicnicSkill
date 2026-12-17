import json
from pathlib import Path


def test_interaction_model_supports_manual_slot_elicitation():
    model_path = Path(__file__).parents[1] / "models" / "fr-FR-intents.json"
    model = json.loads(model_path.read_text(encoding="utf-8"))["interactionModel"]
    assert model["languageModel"]["invocationName"] == "panier pique nique"
    language_intents = {
        intent["name"]: intent
        for intent in model["languageModel"]["intents"]
    }
    dialog_intents = {
        intent["name"]: intent
        for intent in model["dialog"]["intents"]
    }
    prompts = {prompt["id"]: prompt for prompt in model["prompts"]}

    choice_slot = next(
        slot
        for slot in language_intents["ChooseProductIntent"]["slots"]
        if slot["name"] == "choice"
    )
    add_product_samples = language_intents["AddProductIntent"]["samples"]
    assert "Ajoute {product}" in add_product_samples
    assert "Ajouter {product}" in add_product_samples
    assert "Je veux {product}" in add_product_samples
    cart_intent = language_intents["CartTotalIntent"]
    assert cart_intent["slots"] == []
    assert "quel est le prix de mon panier" in cart_intent["samples"]
    cancel_addition_samples = language_intents["CancelAdditionIntent"]["samples"]
    assert {
        "annule l'ajout",
        "annule cet ajout",
        "annule l'ajout en cours",
        "annule ma demande",
        "reviens en arrière",
        "annule",
        "annuler",
    }.issubset(cancel_addition_samples)
    assert "AMAZON.NavigateHomeIntent" in language_intents
    assert "{choice}" in choice_slot["samples"]
    assert {
        "{quantity}", "mets en {quantity}", "ajoute en {quantity}",
        "ajoutes en {quantity}",
    }.issubset(language_intents["ChooseProductIntent"]["samples"])
    assert model["dialog"]["delegationStrategy"] == "SKILL_RESPONSE"

    for intent_name, expected_slots in {
        "AddProductIntent": {"product", "quantity"},
        "ChooseProductIntent": {"choice", "quantity"},
    }.items():
        configured_slots = {
            slot["name"]: slot
            for slot in dialog_intents[intent_name]["slots"]
        }
        assert set(configured_slots) == expected_slots
        for slot in configured_slots.values():
            assert slot["elicitationRequired"]
            prompt_id = slot["prompts"]["elicitation"]
            assert prompt_id
            assert prompt_id in prompts
            assert prompts[prompt_id]["variations"]
