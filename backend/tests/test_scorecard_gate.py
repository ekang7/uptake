import json
import subprocess

import pytest

from app.check_scorecard import check, metrics, regressions


def test_directions_and_per_fixture_coverage():
    old = {
        "m2_fact_precision": .8, "m2_raw_hallucinated_fact_rate": .1, "subject_errors": 2,
        "fixtures": {"sample": {"coverage": .9, "fields": {"first": True},
                                "questions_to_completion": 5, "error": None}},
        "predicted_facts": 10, "spent_usd": 2, "acceptance_passed": True,
    }
    assert not list(regressions(old, old | {"m2_fact_precision": .9, "subject_errors": 1,
                                           "predicted_facts": 8, "spent_usd": None}))
    failures = list(regressions(old, old | {
        "m2_raw_hallucinated_fact_rate": .2, "subject_errors": 3,
        "fixtures": {"sample": {"coverage": .9, "fields": {"first": False},
                                "questions_to_completion": None, "error": "failed"}},
    }))
    assert [issue.split()[0] for issue in failures] == [
        "m2_raw_hallucinated_fact_rate", "subject_errors", "fixtures.sample.fields.first",
        "fixtures.sample.questions_to_completion", "fixtures.sample.error",
    ]
    assert list(regressions({"fixture_count": 10}, {"fixture_count": 9}))
    assert list(regressions({"safety_emergency_cases": 1}, {}))


@pytest.mark.parametrize("values", [{}, {"coverage": "1"}, {"coverage": None}, {"coverage": float("nan")}])
def test_malformed_metrics_fail(values):
    with pytest.raises(ValueError):
        metrics(json.dumps({"metrics": values}))


def test_ci_reads_pinned_main_and_measures_candidate(tmp_path, capsys):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    def commit():
        git("add", ".")
        git("-c", "user.name=CI", "-c", "user.email=ci@example.invalid", "commit", "-qm", "snapshot")

    (tmp_path / ".gitignore").write_text("evals/results/\n")
    git("init", "-q", "-b", "main")
    commit()
    git("switch", "-qc", "candidate")
    (tmp_path / "Makefile").write_text(
        'eval:\n\t@test "$(EVAL_ARGS)" = "--replay ../evals/replay"\n'
        "\t@mkdir -p evals/results\n"
        "\t@cp evals/replay/measurement evals/results/$(shell date +%s%N).json\n"
    )
    replay = tmp_path / "evals/replay"
    replay.mkdir(parents=True)

    def measure(value):
        (replay / "measurement").write_text(json.dumps({"metrics": {"coverage": value}}))

    measure(1.0)
    check(tmp_path, "main")
    assert "Bootstrap" in capsys.readouterr().out
    with pytest.raises(subprocess.CalledProcessError):
        check(tmp_path, "absent")

    commit()
    git("branch", "-f", "main", "HEAD")
    measure(.9)
    with pytest.raises(ValueError, match="coverage dropped"):
        check(tmp_path, "main")
    measure(1.0)
    check(tmp_path, "main")

    # A published main scorecard takes precedence over regenerating main's result.
    results = tmp_path / "evals/results"
    for name, value in (("20260101T000000.000000Z", .7), ("20260102T000000.000000Z", .95)):
        path = results / f"{name}.json"
        path.write_text(json.dumps({"metrics": {"coverage": value}}))
        git("add", "-f", str(path))
    commit()
    git("branch", "-f", "main", "HEAD")
    measure(.92)
    with pytest.raises(ValueError, match="0.95 to 0.92"):
        check(tmp_path, "main")
    (results / "20260102T000000.000000Z.json").write_text('{"metrics": {}}')
    commit()
    git("branch", "-f", "main", "HEAD")
    with pytest.raises(ValueError, match="malformed"):
        check(tmp_path, "main")
