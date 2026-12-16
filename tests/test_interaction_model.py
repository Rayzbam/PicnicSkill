import json
from pathlib import Path


def test_interaction_model_supports_manual_slot_elicitation():
    model_path = Path(__file__).parents[1] / "models" / "fr-FR-intents.json"
    model = json.loads(model_path.read_text(encoding="utf-8"))
    assert model["languageModel"]["invocationName"] == "courses picnic"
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
    assert "{choice}" in choice_slot["samples"]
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
