"""Loader for schemas/intake_form.yaml (format: SPEC §3[D])."""
from functools import cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, model_validator

from app.models import FieldInput

FORM_PATH = Path(__file__).resolve().parents[2] / "schemas" / "intake_form.yaml"

# A leaf is a field's input (SPEC §3[D]): a narrative, one text answer, a date, or a checklist of options.
type Node = Literal["str", "text", "date"] | list[str] | dict[str, Node]
INPUTS = {
    "str": FieldInput(answer_types=["free_text", "date", "scale"]),
    "text": FieldInput(answer_types=["free_text"]),
    "date": FieldInput(answer_types=["date"]),
}


def _leaves(node: dict, prefix: str = ""):
    for key, child in node.items():
        path = prefix + key
        if isinstance(child, dict):
            yield from _leaves(child, path + ".")
        else:
            yield path


def _leaf(node: dict, field_id: str):
    for key in field_id.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


def _under(path: str, parent: str) -> bool:
    return path == parent or path.startswith(parent + ".")


class IntakeForm(BaseModel):
    name: str
    sections: dict[str, Node]
    clinician_only: list[str]

    @model_validator(mode="after")
    def _clinician_only_resolves(self):
        fields = self.field_ids()
        bad = [p for p in self.clinician_only if not any(_under(f, p) for f in fields)]
        if bad:
            raise ValueError(f"clinician_only paths not in the form: {bad}")
        return self

    def field_ids(self) -> list[str]:
        """Every leaf, as a dotted path from the root, in form order."""
        return list(_leaves(self.sections))

    def target_field_ids(self) -> list[str]:
        return [f for f in self.field_ids() if not any(_under(f, p) for p in self.clinician_only)]

    def is_target(self, field_id: str) -> bool:
        return field_id in self.target_field_ids()

    def field_input(self, field_id: str) -> FieldInput | None:
        """None for a path that is not a field of this form."""
        leaf = _leaf(self.sections, field_id)
        if isinstance(leaf, list):
            return FieldInput(answer_types=["choice"], choices=leaf)
        return INPUTS.get(leaf) if isinstance(leaf, str) else None


def load_intake_form(path: Path = FORM_PATH) -> IntakeForm:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    clinician_only = data.pop("clinician_only")
    ((name, sections),) = data.items()  # exactly one form per file
    return IntakeForm(name=name, sections=sections, clinician_only=clinician_only)


@cache
def _default_form() -> IntakeForm:
    return load_intake_form()


def target_field_ids() -> list[str]:
    return _default_form().target_field_ids()


def is_target(field_id: str) -> bool:
    return _default_form().is_target(field_id)


def field_input(field_id: str) -> FieldInput | None:
    return _default_form().field_input(field_id)
