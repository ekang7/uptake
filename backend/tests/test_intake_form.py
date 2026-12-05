import pytest
from pydantic import ValidationError

from app.intake_form import IntakeForm, is_target, load_intake_form, target_field_ids


def test_targets():
    form = load_intake_form()
    assert len(form.target_field_ids()) == 37
    assert form.is_target("chief_complaint.primary_dermatology_concern")
    assert form.is_target("patient_information.patient_details.name")
    assert not form.is_target("patient_information.patient_details.provider")
    assert not form.is_target("objective.vitals.weight")
    assert not form.is_target("subjective")
    assert target_field_ids() == form.target_field_ids()
    assert is_target("chief_complaint.primary_dermatology_concern")


@pytest.mark.parametrize("path", ["nope", "objectiv", "objective.vitals.nope"])
def test_bad_clinician_only_path_rejected(path):
    with pytest.raises(ValidationError, match="not in the form"):
        IntakeForm(name="f", sections={"objective": {"vitals": {"weight": "str"}}}, clinician_only=[path])
