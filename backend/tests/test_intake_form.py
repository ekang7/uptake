import pytest

from app.intake_form import load_fact_field_map, load_intake_form


def test_load_intake_form():
    form = load_intake_form()
    assert form.name == "dermatology_soap_note"
    assert len(form.leaf_fields) == 106
    assert len(form.target_fields) == 37
    for field_id in (
        "objective.vitals.temperature",
        "patient_information.patient_details.provider",
    ):
        assert field_id in form.leaf_fields
        assert field_id not in form.target_fields


@pytest.mark.parametrize(
    ("document", "error"),
    [
        ("demo: {section: {field: str}}\nclinician_only: [section.typo]", "section.typo"),
        ("demo: {section: {field: int}}\nclinician_only: []", "str"),
        ("demo: {field: str}\nsecond: {field: str}\nclinician_only: []", "one named form"),
    ],
)
def test_invalid_forms(tmp_path, document, error):
    path = tmp_path / "intake.yaml"
    path.write_text(document, encoding="utf-8")

    with pytest.raises(ValueError, match=error):
        load_intake_form(path)


def test_fact_mappings_accept_category_and_attribute_with_multiple_targets(tmp_path):
    form = load_intake_form()
    assert load_fact_field_map(form)["symptom.onset"]
    first, second, *_ = form.target_fields
    path = tmp_path / "mappings.yaml"
    path.write_text(f"symptom: [{first}]\nsymptom.onset: [{first}, {second}]", encoding="utf-8")

    assert load_fact_field_map(form, path) == {
        "symptom": [first],
        "symptom.onset": [first, second],
    }


@pytest.mark.parametrize(
    "document",
    [
        "unknown.onset: [chief_complaint.primary_dermatology_concern]",
        "symptom.onset.extra: [chief_complaint.primary_dermatology_concern]",
        "symptom: []",
        "symptom: chief_complaint.primary_dermatology_concern",
        "symptom: [subjective]",
        "symptom: [unknown.field]",
        "symptom: [chief_complaint.primary_dermatology_concern, objective.vitals.temperature]",
    ],
)
def test_invalid_fact_mappings(tmp_path, document):
    path = tmp_path / "mappings.yaml"
    path.write_text(document, encoding="utf-8")

    with pytest.raises(ValueError):
        load_fact_field_map(load_intake_form(), path)
