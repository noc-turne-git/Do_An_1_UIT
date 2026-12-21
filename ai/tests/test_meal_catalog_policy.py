from ai.agents.budget.contracts import BudgetRole, Group, Unit
from ai.agents.budget.scoring import complete_visit_references
from scripts.backfill_meal_catalog import annotations
from shared.catalog_dishes import literal_dishes


def test_missing_visit_reference_uses_compatible_group_without_new_demand():
    ref = BudgetRole(group=Group.SIGHTSEEING, role='beach', count=2, weight=1,
                     price_unit=Unit.VISIT, reference_budget=500_000)
    refs = complete_visit_references([ref], {'p': (Group.SIGHTSEEING, 'culture_history', Unit.VISIT),
                                           'h': (Group.ACCOMMODATION, 'night', Unit.NIGHT)})
    assert len(refs) == 2 and refs[0] == ref
    assert refs[1].reference_budget == 500_000 and refs[1].count == 0
    assert len(complete_visit_references(refs, {'p': (Group.SIGHTSEEING, 'culture_history', Unit.VISIT)})) == 2


def test_unknown_evidence_stays_unknown_and_name_does_not_infer_breakfast():
    row = dict(place_id='unknown', name='Cơm gà', primary_taxonomy='restaurant', price=None)
    meals, dishes, evidence = annotations(row)
    assert meals is None and dishes == ['chicken_rice']
    assert evidence['dish_basis'] == 'catalog_name_estimate'
    row['price'] = {'agent_c_budget': {'default_rate': {'service_scope': 'main_dish_meal'}}}
    meals, _, _ = annotations(row)
    assert meals == ['lunch', 'dinner']


def test_catalog_review_handles_accents_longer_dish_names_and_descriptions():
    assert literal_dishes('Phố ẩm thực Vĩnh Khánh')[0] == []
    assert literal_dishes('Bánh canh chả cá')[0] == ['banh_canh']
    assert literal_dishes('Bún chả cá Bà Lữ')[0] == ['fish_noodle']
    assert literal_dishes('Nhà hàng', 'Chuyên cơm cháy, thịt dê núi.')[0] == ['crispy_rice', 'goat_meat']


def test_banh_can_breakfast_needs_a_morning_window_and_preserves_reviewed_services():
    period = dict(weekday=1, open='06:00', close='21:00', is_closed=False)
    row = dict(place_id='estimated', name='Bánh căn', primary_taxonomy='local_food',
               price={'scope': 'main_dish_meal'}, visit_duration={'typical_minutes': 45},
               opening_hours=dict(timezone='Asia/Ho_Chi_Minh', weekly_schedule=[period], special_hours=[]))
    meals, dishes, evidence = annotations(row)
    assert dishes == ['banh_can'] and meals == ['breakfast', 'lunch', 'dinner']
    assert evidence['externally_verified'] is False
    assert evidence['breakfast_basis'] == 'banh_can_with_morning_service_window'
    assert annotations({**row, 'name': 'Bánh canh'})[0] == ['lunch', 'dinner']
    assert annotations({**row, 'place_id': 'candidate-nha_trang-2c5bba78343e'})[0] == ['breakfast', 'dinner']
    assert annotations({**row, 'opening_hours': None})[0] == ['lunch', 'dinner']
    for opening in ('09:30', '14:00'):
        period['open'] = opening
        assert annotations(row)[0] == ['lunch', 'dinner']


def test_multi_dish_menu_is_not_assumed_to_repeat_one_specific_dish():
    from types import SimpleNamespace
    from ai.planning.scheduling_policy import meal_specialty, type_day_allowance, dish_allowance
    assert meal_specialty(SimpleNamespace(dish_types=['chicken_rice'])) == 'chicken_rice'
    assert meal_specialty(SimpleNamespace(dish_types=['chicken_rice','fish_noodle'])) is None
    assert meal_specialty(SimpleNamespace(dish_types=None)) is None
    assert [type_day_allowance(n) for n in (2,3,4,6,7)] == [1,1,2,2,3]
    assert [dish_allowance(n) for n in (2,3,4,6,7)] == [1,2,2,3,4]
