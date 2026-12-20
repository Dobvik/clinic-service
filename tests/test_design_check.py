"""Проверка скрипта design_check.py: структура документа проектирования."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / ".github" / "scripts" / "design_check.py"
TEMPLATE = ROOT / "docs" / "design" / "template.md"
VALID = Path(__file__).with_name("fixtures") / "design_valid.md"
SECTIONS = ("Требования и допущения", "Модель данных", "Контракты API", "Сценарии проверки")


@pytest.fixture(scope="module")
def design_check() -> ModuleType:
    spec = importlib.util.spec_from_file_location("design_check", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def valid() -> str:
    return VALID.read_text(encoding="utf-8")


def swap(text: str, old: str, new: str) -> str:
    """Заменяет первый найденный фрагмент; образец должен его содержать."""
    assert old in text, f"в образце нет фрагмента: {old}"
    return text.replace(old, new, 1)


def run(*args: str) -> tuple[int, str]:
    process = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "PYTHONUTF8": "1"},
        cwd=ROOT,
    )
    return process.returncode, process.stdout + process.stderr


def test_valid_document_passes(design_check: ModuleType, valid: str) -> None:
    report = design_check.check(valid)
    assert report.problems == []
    assert [operation.id for operation in report.operations] == [f"OP-{n}" for n in range(1, 7)]
    assert report.covered_rules == {"П1", "П2", "П3", "П4"}
    assert all(operation.examples >= 1 for operation in report.operations)


def test_facts_describe_tables(design_check: ModuleType, valid: str) -> None:
    facts = design_check.facts(design_check.check(valid), "docs/design/departments.md")
    assert "OP-1 GET /api/patients/{patient_id}/notes: успех 200; ошибки: 404, 422" in facts
    assert "без номера правила: 1 (S1)" in facts
    assert "П3: N3" in facts
    assert "Замечаний проверки структуры: нет" in facts


@pytest.mark.parametrize("title", SECTIONS)
def test_missing_section_is_reported(design_check: ModuleType, valid: str, title: str) -> None:
    report = design_check.check(swap(valid, f"## {title}", f"## {title} и другое"))
    assert f"Нет раздела «{title}»." in report.problems


def test_numbered_heading_and_other_case_are_accepted(design_check: ModuleType, valid: str) -> None:
    report = design_check.check(swap(valid, "## Модель данных", "## 2. модель ДАННЫх"))
    assert report.problems == []


def test_duplicate_section_is_reported(design_check: ModuleType, valid: str) -> None:
    text = swap(valid, "## Сценарии проверки", "## Сценарии проверки\n\n## Модель данных")
    assert any(
        "встречается несколько раз" in problem for problem in design_check.check(text).problems
    )


def test_html_comments_are_ignored(design_check: ModuleType, valid: str) -> None:
    guidance = "<!--\n## Контракты API\n| ID | Метод |\n|---|---|\n| OP-9 | GET |\n-->\n"
    assert design_check.check(guidance + valid).problems == []


def test_heading_inside_code_block_is_not_a_section(design_check: ModuleType, valid: str) -> None:
    text = swap(valid, "## Модель данных", "## Проект данных")
    text = swap(text, "```json\n[{", "```json\n## Модель данных\n[{")
    assert "Нет раздела «Модель данных»." in design_check.check(text).problems


def test_placeholder_is_reported_with_line(design_check: ModuleType, valid: str) -> None:
    text = swap(valid, "Регистратор оставляет", "{{кто}} оставляет")
    line = text[: text.index("{{кто}}")].count("\n") + 1
    problems = design_check.check(text).problems
    assert any(
        "В разделе «Требования и допущения» осталась незаполненная заглушка" in problem
        and f"(строка {line})" in problem
        for problem in problems
    ), problems


def test_almost_empty_section_is_reported(design_check: ModuleType, valid: str) -> None:
    body = valid.split("## Модель данных\n", 1)[1].split("## Контракты API", 1)[0]
    problems = design_check.check(valid.replace(body, "\n\n")).problems
    assert "Раздел «Модель данных» пуст или почти пуст." in problems


def test_operations_table_is_required(design_check: ModuleType, valid: str) -> None:
    header = "| ID | Метод | Путь | Назначение | Успех | Ошибки |\n|---|---|---|---|---|---|\n"
    problems = design_check.check(swap(valid, header, "")).problems
    assert any("нет таблицы операций" in problem for problem in problems), problems


def test_operations_table_needs_every_column(design_check: ModuleType, valid: str) -> None:
    text = swap(valid, "| Назначение | Успех | Ошибки |", "| Назначение | Ошибки |")
    problems = design_check.check(text).problems
    assert any("не хватает колонок: «Успех»" in problem for problem in problems), problems


@pytest.mark.parametrize(
    ("old", "new", "fragment"),
    [
        ("| OP-1 | GET |", "| OP-1 | GETT |", "метод «GETT» не распознан"),
        ("OP-2 | POST | /api/", "OP-2 | POST | api/", "должен начинаться с /"),
        ("| Добавить заметку | 201 |", "| Добавить заметку | 418 |", "в «Успехе» нужен код"),
        ("| 200 | 404, 409, 422 |", "| 200 | отказ |", "в «Ошибках» нужны коды"),
        ("| OP-5 | DELETE |", "| OP-2 | DELETE |", "Операция OP-2: ID повторяется"),
        ("| OP-5 | DELETE |", "| | DELETE |", "не заполнен ID"),
        ("| 200 | 404, 409, 422 |", "| 200 | 404, 409, 422 | лишняя |", "ячеек вместо"),
    ],
)
def test_invalid_operation_row(
    design_check: ModuleType, valid: str, old: str, new: str, fragment: str
) -> None:
    problems = design_check.check(swap(valid, old, new)).problems
    assert any(fragment in problem for problem in problems), problems


def test_too_few_operations(design_check: ModuleType, valid: str) -> None:
    row = "| OP-6 | GET | /api/notes | Заметки всех пациентов | 200 | — |\n"
    problems = design_check.check(valid.replace(row, "")).problems
    assert any("нужно не меньше 6" in problem for problem in problems), problems


def test_operation_without_example(design_check: ModuleType, valid: str) -> None:
    text = swap(valid, "### OP-3 —", "### Одна заметка без номера")
    problems = design_check.check(text).problems
    assert any("Операция OP-3: нет примера" in problem for problem in problems), problems


def test_scenarios_table_is_required(design_check: ModuleType, valid: str) -> None:
    header = "| ID | Сценарий | Операции | Правило | Ожидаемый результат |\n|---|---|---|---|---|\n"
    problems = design_check.check(swap(valid, header, "")).problems
    assert any("нет таблицы сценариев" in problem for problem in problems), problems


@pytest.mark.parametrize(
    ("old", "new", "fragment"),
    [
        ("| OP-2 | П3 | 422", "| OP-2 | П1 | 422", "Нет сценария на нарушение правила П3"),
        (
            "| OP-4 | П2 | 409",
            "| OP-4 | П2 | отказ",
            "Сценарий N2: в негативном сценарии назовите код",
        ),
        (
            "| OP-2 | П4 |",
            "| OP-4 | правило четыре |",
            "Сценарий N4: в колонке «Правило» не распознан",
        ),
        ("| OP-2, OP-1 |", "| OP-2, OP-9 |", "Сценарий S1: в «Операциях» нет такой операции"),
        ("| N4 |", "| N1 |", "Сценарий N1: ID повторяется"),
        (
            "| Заметка возвращается с id и автором |",
            "| |",
            "Сценарий S1: не заполнен ожидаемый результат",
        ),
    ],
)
def test_invalid_scenario_row(
    design_check: ModuleType, valid: str, old: str, new: str, fragment: str
) -> None:
    problems = design_check.check(swap(valid, old, new)).problems
    assert any(fragment in problem for problem in problems), problems


def test_positive_scenario_is_required(design_check: ModuleType, valid: str) -> None:
    text = swap(valid, "| OP-2, OP-1 | — |", "| OP-2, OP-1 | П1 |")
    problems = design_check.check(text).problems
    assert (
        "Нет позитивного сценария: нужен успешный путь с прочерком в колонке «Правило»." in problems
    )


def test_template_is_not_ready_until_filled(design_check: ModuleType) -> None:
    report = design_check.check(TEMPLATE.read_text(encoding="utf-8"))
    assert any("незаполненная заглушка" in problem for problem in report.problems)
    # Образец из комментария-подсказки не считается за работу студента.
    assert len(report.operations) == 1


def test_cli_exit_codes() -> None:
    code, output = run(str(VALID))
    assert code == 0
    assert "Документ в порядке" in output
    code, output = run(str(TEMPLATE))
    assert code == 1
    assert "не проходит проверку" in output
    assert run(str(ROOT / "docs" / "design" / "missing.md"))[0] == 2


def test_cli_facts_flag() -> None:
    code, output = run(str(VALID), "--facts")
    assert code == 0
    assert "Операций в таблице: 6" in output
    # Факты нужны боту и для незаполненного документа: код возврата — 0, без списка замечаний.
    code, output = run(str(TEMPLATE), "--facts")
    assert code == 0
    assert "Замечаний проверки структуры: 16" in output
    assert "не проходит проверку" not in output
