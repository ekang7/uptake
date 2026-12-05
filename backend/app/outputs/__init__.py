"""Shared data for the provider, patient and export views."""

from app.models import (
    CitedStatement,
    Contract,
    FactEvidence,
    FactId,
    Summary,
    TimelineRow,
)


class FactSource(Contract):
    id: FactId
    evidence: list[FactEvidence]


class PatientView(Contract):
    concerns: list[CitedStatement]
    questions_and_goals: list[CitedStatement]
    patient_reported_measurements_and_results: list[CitedStatement]
    ai_suggestions_and_researched_conditions: list[CitedStatement]


class IntakeOutput(Contract):
    summary: Summary
    timeline: list[TimelineRow]
    facts: list[FactSource]
    patient_view: PatientView
