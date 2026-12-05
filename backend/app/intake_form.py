from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, Field, StringConstraints, TypeAdapter, model_validator
from yaml.constructor import ConstructorError

from app.models import FactCategory, FieldId

SCHEMAS_DIR = Path(__file__).resolve().parents[2] / "schemas"

type PathSegment = Annotated[str, StringConstraints(pattern=r"^[^.\s]+$")]
type Section = Annotated[dict[PathSegment, Section | Literal["str"]], Field(min_length=1)]
_FACT_CATEGORIES = "|".join(FactCategory)
type FactMappingKey = Annotated[
    str, StringConstraints(pattern=rf"^({_FACT_CATEGORIES})(\.[^.\s]+)?$")
]
type MappingTargets = Annotated[list[FieldId], Field(min_length=1)]


class FormLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise ConstructorError(None, None, "duplicate mapping key", node.start_mark)
        return mapping


def _read_yaml(path: Path) -> object:
    return yaml.load(path.read_text(encoding="utf-8"), Loader=FormLoader)


def _nodes(section: Section, prefix: str = ""):
    for key, node in section.items():
        path = f"{prefix}{key}"
        yield path, node
        if isinstance(node, dict):
            yield from _nodes(node, f"{path}.")


class IntakeForm(BaseModel):
    name: PathSegment
    sections: Section
    clinician_only: list[FieldId]

    @model_validator(mode="after")
    def validate_clinician_paths(self) -> Self:
        unknown = set(self.clinician_only) - dict(_nodes(self.sections)).keys()
        if unknown:
            raise ValueError(f"unknown clinician_only paths: {', '.join(sorted(unknown))}")
        return self

    @property
    def leaf_fields(self) -> dict[str, Literal["str"]]:
        return {path: node for path, node in _nodes(self.sections) if node == "str"}

    @property
    def target_fields(self) -> dict[str, Literal["str"]]:
        excluded = set(self.clinician_only)
        prefixes = tuple(f"{path}." for path in excluded)
        return {
            path: leaf_type
            for path, leaf_type in self.leaf_fields.items()
            if path not in excluded and not path.startswith(prefixes)
        }


def load_intake_form(path: Path = SCHEMAS_DIR / "intake_form.yaml") -> IntakeForm:
    document = _read_yaml(path)
    if not isinstance(document, dict) or len(document) != 2 or "clinician_only" not in document:
        raise ValueError("expected exactly one named form and a clinician_only list")
    clinician_only = document.pop("clinician_only")
    [(name, sections)] = document.items()
    return IntakeForm(name=name, sections=sections, clinician_only=clinician_only)


def load_fact_field_map(
    form: IntakeForm, path: Path = SCHEMAS_DIR / "fact_field_map.yaml"
) -> dict[FactMappingKey, MappingTargets]:
    mappings = TypeAdapter(dict[FactMappingKey, MappingTargets]).validate_python(_read_yaml(path))
    invalid = {target for targets in mappings.values() for target in targets} - form.target_fields.keys()
    if invalid:
        raise ValueError(f"mappings must target non-clinician leaves: {', '.join(sorted(invalid))}")
    return mappings
