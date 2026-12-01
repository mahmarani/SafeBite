"""Regression coverage for common real-world nutrition-panel layouts."""

from backend.services.food.nutrition import parse_nutrition_section
from backend.services.food.risk_engine import evaluate_risk_rules
from backend.api.orchestrator import _compute_health_score, _score_to_grade


def test_dual_column_panel_uses_per_100g_values():
    parsed = parse_nutrition_section(
        "Per serving 30g Per 100g Total Fat 4g 13g "
        "Saturated Fat 1g 3.3g Sugars 5g 16.7g Sodium 170mg 567mg"
    )
    assert parsed["total_fat_g"].value_per_100g == 13.0
    assert parsed["saturated_fat_g"].value_per_100g == 3.3
    assert parsed["sugars_g"].value_per_100g == 16.7
    assert parsed["sodium_mg"].value_per_100g == 567.0


def test_trans_fat_does_not_create_a_second_total_fat_value():
    parsed = parse_nutrition_section(
        "Serving Size 28g Total Fat 8g Saturated Fat 3g Trans Fat 0g "
        "Sodium 170mg Total Sugars 2g"
    )
    assert parsed["total_fat_g"].status == "known"
    assert parsed["total_fat_g"].value == 8.0
    assert parsed["total_fat_g"].value_per_100g == 28.5714


def test_per_can_drink_is_normalized_to_per_100ml_without_mixing_rows():
    text = (
        "Nutrition Facts Per 1 can (355 ml) Fat / Lipides 0 g Sodium 25 mg "
        "Sugars / Sucres 39 g Protein 0 g"
    )
    parsed = parse_nutrition_section(text)
    assert parsed["total_fat_g"].value_per_100ml == 0.0
    assert parsed["sugars_g"].status == "known"
    assert parsed["sugars_g"].value_per_100ml == 10.9859
    assert parsed["sodium_mg"].value_per_100ml == 7.0423

    risk = evaluate_risk_rules({"nutrition": text, "ingredients": "", "allergens": ""}, [])
    assert risk.nutrient_levels["sugars_g"] == "high"


def test_full_sugar_soft_drink_cannot_receive_a_mid_range_grade():
    """Low fat/sodium must not cancel the sugar in a full 355ml can."""
    text = (
        "Nutrition Facts Per 1 can (355 ml) Calories 140 Fat 0 g "
        "Sodium 25 mg Carbohydrate 39 g Sugars 39 g Protein 0 g"
    )
    risk = evaluate_risk_rules({"nutrition": text, "ingredients": "", "allergens": ""}, [])
    score, status = _compute_health_score(risk.nutrient_levels, risk.detected_additives)

    assert risk.nutrient_levels == {
        "total_fat_g": "low",
        "saturated_fat_g": "unknown",
        "sugars_g": "high",
        "sodium_mg": "low",
    }
    assert (score, status, _score_to_grade(score)) == (48.0, "Requires attention", "E")


def test_salty_chip_label_scores_lower_than_its_green_sugar_field():
    text = (
        "Nutrition Facts Serving Size 1 oz (28g) Total Fat 10g "
        "Saturated Fat 1.5g Sodium 170mg Sugars less than 1g"
    )
    risk = evaluate_risk_rules({"nutrition": text, "ingredients": "", "allergens": ""}, [])
    score, status = _compute_health_score(risk.nutrient_levels, risk.detected_additives)

    assert risk.nutrient_levels == {
        "total_fat_g": "high",
        "saturated_fat_g": "high",
        "sugars_g": "low",
        "sodium_mg": "high",
    }
    assert (score, status, _score_to_grade(score)) == (53.0, "Requires attention", "D")
