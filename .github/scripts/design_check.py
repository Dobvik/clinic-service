"""Проверка структуры документа проектирования и сбор фактов для бота.

Читает только структуру: четыре раздела, таблицу операций API и таблицу сценариев.
Смысл документа оценивают преподаватель и бот. Зависимостей нет: скрипт работает
и в workflow, и у студента локально.

    python .github/scripts/design_check.py docs/design/departments.md
    python .github/scripts/design_check.py docs/design/departments.md --facts

Код возврата: 0 — замечаний нет, 1 — есть замечания, 2 — документ не прочитан.
С ключом --facts печатает только разобранные таблицы для бота и возвращает 0,
если документ прочитан, даже когда есть замечания.
"""

import argparse
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

TEMPLATE = "docs/design/template.md"
SECTIONS = ("Требования и допущения", "Модель данных", "Контракты API", "Сценарии проверки")
FREE_FORM_SECTIONS = SECTIONS[:2]
DEFAULT_RULES = ("П1", "П2", "П3", "П4")
DEFAULT_MIN_OPERATIONS = 6
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
OPERATION_HEADER = "| ID | Метод | Путь | Назначение | Успех | Ошибки |"
OPERATION_COLUMNS = {  # Колонка таблицы → поле Operation.
    "id": "id",
    "метод": "method",
    "путь": "path",
    "успех": "success",
    "ошибки": "errors",
}
SCENARIO_HEADER = "| ID | Сценарий | Операции | Правило | Ожидаемый результат |"
SCENARIO_COLUMNS = {"id": "id", "правило": "rule", "ожидаемый результат": "expected"}
LABELS = {
    "id": "ID",
    "метод": "Метод",
    "путь": "Путь",
    "успех": "Успех",
    "ошибки": "Ошибки",
    "правило": "Правило",
    "ожидаемый результат": "Ожидаемый результат",
}
MIN_SECTION_CHARS = 40
MAX_REPORTED = 40

COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
PLACEHOLDER = "{{"
HEADING = re.compile(r"(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE = re.compile(r"(`{3,}|~{3,})")
RULE = re.compile(r"П\d+", re.IGNORECASE)
STATUS = re.compile(r"(?<!\d)[1-5]\d{2}(?!\d)")
NO_RULE = frozenset(("", "—", "–", "-", "нет"))


@dataclass
class Heading:
    line: int  # Номер строки с единицы.
    level: int
    title: str


@dataclass
class Table:
    header: list[str]
    rows: list[list[str]]
    line: int  # Номер строки с заголовком.

    @property
    def end(self) -> int:
        """Номер строки после последней строки таблицы."""
        return self.line + 2 + len(self.rows)


@dataclass
class Structure:
    headings: list[Heading] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    fenced: set[int] = field(default_factory=set)  # Строки внутри блоков кода.
    openings: set[int] = field(default_factory=set)  # Строки, открывающие блок кода.


@dataclass
class Operation:
    id: str = ""
    method: str = ""
    path: str = ""
    success: str = ""
    errors: str = ""
    line: int = 0
    examples: int = 0

    @property
    def label(self) -> str:
        return f"Операция {self.id}" if self.id else f"Операция (строка {self.line})"


@dataclass
class Scenario:
    id: str = ""
    rule: str = ""
    expected: str = ""
    operations: list[str] = field(default_factory=list)
    line: int = 0

    @property
    def label(self) -> str:
        return f"Сценарий {self.id}" if self.id else f"Сценарий (строка {self.line})"

    @property
    def rules(self) -> list[str]:
        return self.rule.split(", ") if self.rule else []


@dataclass
class Report:
    rules: tuple[str, ...]
    sections: dict[str, bool] = field(default_factory=dict)
    operations: list[Operation] = field(default_factory=list)
    scenarios: list[Scenario] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    filled_lines: int = 0
    chars: int = 0

    @property
    def covered_rules(self) -> set[str]:
        return {rule for scenario in self.scenarios for rule in scenario.rules}


def normalize(title: str) -> str:
    """Заголовок без номера и регистра: «2. Модель данных» совпадает с «Модель данных»."""
    title = re.sub(r"^\d+[.)]\s*", "", title.strip())
    return re.sub(r"\s+", " ", title).casefold().replace("ё", "е").rstrip(":.")


def plural(count: int, one: str, few: str, many: str) -> str:
    """Русская форма счёта: 1 строка, 2 строки, 5 строк, 21 строка."""
    if count % 100 in (11, 12, 13, 14):
        return many
    if count % 10 == 1:
        return one
    return few if count % 10 in (2, 3, 4) else many


def strip_comments(text: str) -> str:
    """Подсказки в HTML-комментариях не учитываются; строки сохраняют номера."""
    return COMMENT.sub(lambda match: "\n" * match.group().count("\n"), text)


def split_row(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line)]


def is_separator(line: str) -> bool:
    cells = split_row(line)
    return bool(cells) and all(re.fullmatch(r":?-{1,}:?", cell) for cell in cells)


def parse_markdown(lines: list[str]) -> Structure:
    """Заголовки и таблицы вне блоков кода, а также номера строк блоков кода."""
    structure = Structure()
    index = 0
    while index < len(lines):
        line = lines[index]
        marker = FENCE.match(line.lstrip())
        if marker:
            closing = marker.group(1)[0] * len(marker.group(1))
            structure.openings.add(index + 1)
            index += 1
            while index < len(lines) and not lines[index].lstrip().startswith(closing):
                structure.fenced.add(index + 1)
                index += 1
            index += 1
            continue
        heading = HEADING.match(line)
        if heading:
            structure.headings.append(Heading(index + 1, len(heading.group(1)), heading.group(2)))
        elif (
            line.lstrip().startswith("|")
            and index + 1 < len(lines)
            and is_separator(lines[index + 1])
        ):
            end = index + 2
            while end < len(lines) and lines[end].lstrip().startswith("|"):
                end += 1
            header = split_row(line)
            structure.tables.append(
                Table(header, [split_row(row) for row in lines[index + 2 : end]], index + 1)
            )
            index = end
            continue
        index += 1
    return structure


def column_index(header: list[str]) -> dict[str, int]:
    """Нормализованное имя колонки → её позиция; при повторе имени берётся первая."""
    columns: dict[str, int] = {}
    for position, cell in enumerate(header):
        columns.setdefault(normalize(cell), position)
    return columns


def find_table(tables: list[Table], body: range | None, keys: Iterable[str]) -> Table | None:
    """Первая таблица раздела, в заголовке которой есть все нужные колонки."""
    if body is None:
        return None
    return next(
        (
            table
            for table in tables
            if table.line in body and all(key in column_index(table.header) for key in keys)
        ),
        None,
    )


def id_pattern(identifiers: Iterable[str]) -> re.Pattern[str]:
    alternatives = "|".join(re.escape(item) for item in sorted(identifiers, key=len, reverse=True))
    return re.compile(rf"(?<![\w-])(?:{alternatives})(?![\w-])")


def count_examples(
    lines: list[str],
    structure: Structure,
    body: range,
    table: Table,
    identifiers: list[str],
) -> dict[str, int]:
    """Блок кода относится к операциям, названным в ближайшей строке над ним."""
    counts = dict.fromkeys(identifiers, 0)
    if not identifiers:
        return counts
    pattern = id_pattern(identifiers)
    current: list[str] = []
    for number in body:
        if table.line <= number < table.end or number in structure.fenced:
            continue
        if number in structure.openings:
            for identifier in current:
                counts[identifier] += 1
            continue
        mentioned = list(dict.fromkeys(pattern.findall(lines[number - 1])))
        if mentioned:
            current = mentioned
    return counts


def missing_columns(columns: dict[str, int], required: Iterable[str]) -> str:
    return ", ".join(f"«{LABELS[key]}»" for key in required if key not in columns)


def read_operations(
    table: Table,
    lines: list[str],
    structure: Structure,
    body: range,
    report: Report,
    min_operations: int,
) -> set[str]:
    columns = column_index(table.header)
    missing = missing_columns(columns, OPERATION_COLUMNS)
    if missing:
        report.problems.append(
            f"В таблице операций не хватает колонок: {missing}. "
            f"Образец заголовка: {OPERATION_HEADER}"
        )
        return set()
    seen: set[str] = set()
    for offset, row in enumerate(table.rows):
        if not any(row):
            continue
        if len(row) != len(table.header):
            report.problems.append(
                f"Строка {table.line + 2 + offset} таблицы операций: "
                f"{len(row)} ячеек вместо {len(table.header)}."
            )
            continue
        operation = Operation(
            **{name: row[columns[key]] for key, name in OPERATION_COLUMNS.items()},
            line=table.line + 2 + offset,
        )
        report.operations.append(operation)
        if not operation.id:
            report.problems.append(f"Строка {operation.line} таблицы операций: не заполнен ID.")
        elif operation.id in seen:
            report.problems.append(f"{operation.label}: ID повторяется.")
        seen.add(operation.id)
        if operation.method.upper() not in METHODS:
            report.problems.append(
                f"{operation.label}: метод «{operation.method}» не распознан, "
                "допустимы " + ", ".join(METHODS) + "."
            )
        if not re.fullmatch(r"/\S*", operation.path):
            report.problems.append(
                f"{operation.label}: путь «{operation.path}» должен начинаться с /."
            )
        if not re.fullmatch(r"[23]\d{2}", operation.success):
            report.problems.append(
                f"{operation.label}: в «Успехе» нужен код 2xx или 3xx, а указан «{operation.success}»."
            )
        codes = [code.strip() for code in re.split(r"[,;]", operation.errors) if code.strip()]
        if any(not re.fullmatch(r"[45]\d{2}", code) and code not in NO_RULE for code in codes):
            report.problems.append(
                f"{operation.label}: в «Ошибках» нужны коды 4xx или 5xx через запятую "
                f"либо прочерк, а указано «{operation.errors}»."
            )
    examples = count_examples(
        lines, structure, body, table, [item.id for item in report.operations if item.id]
    )
    for operation in report.operations:
        operation.examples = examples.get(operation.id, 0)
        if operation.id and not operation.examples:
            report.problems.append(
                f"{operation.label}: нет примера. После таблицы нужен заголовок или строка "
                f"с «{operation.id}» и блок кода с запросом и ответом."
            )
    if len(report.operations) < min_operations:
        report.problems.append(
            f"В таблице операций {len(report.operations)} "
            f"{plural(len(report.operations), 'строка', 'строки', 'строк')}, а нужно не меньше "
            f"{min_operations}: не все действия администратора покрыты."
        )
    return seen


def read_scenarios(table: Table, known: set[str], report: Report) -> None:
    columns = column_index(table.header)
    missing = missing_columns(columns, SCENARIO_COLUMNS)
    if missing:
        report.problems.append(
            f"В таблице сценариев не хватает колонок: {missing}. "
            f"Образец заголовка: {SCENARIO_HEADER}"
        )
        return
    seen: set[str] = set()
    for offset, row in enumerate(table.rows):
        if not any(row):
            continue
        if len(row) != len(table.header):
            report.problems.append(
                f"Строка {table.line + 2 + offset} таблицы сценариев: "
                f"{len(row)} ячеек вместо {len(table.header)}."
            )
            continue
        scenario = Scenario(line=table.line + 2 + offset)
        for key, name in SCENARIO_COLUMNS.items():
            setattr(scenario, name, row[columns[key]])
        cell = scenario.rule.strip()
        tokens = list(dict.fromkeys(token.upper() for token in RULE.findall(cell)))
        scenario.rule = ", ".join(tokens)
        if tokens:
            scenario.rule = ", ".join(tokens)
        elif cell.casefold() not in NO_RULE:
            report.problems.append(
                f"{scenario.label}: в колонке «Правило» не распознан номер — "
                "укажите П1–П4 или прочерк."
            )
        if not scenario.expected:
            report.problems.append(f"{scenario.label}: не заполнен ожидаемый результат.")
        elif tokens and not any(
            400 <= int(code) <= 599 for code in STATUS.findall(scenario.expected)
        ):
            report.problems.append(
                f"{scenario.label}: в негативном сценарии назовите код ошибки, например 409."
            )
        if "операции" in columns:
            references = [
                item.strip()
                for item in re.split(r"[,;]", row[columns["операции"]])
                if item.strip() and item.strip() not in NO_RULE
            ]
            scenario.operations = references
            unknown = sorted(set(references) - known)
            if unknown:
                report.problems.append(
                    f"{scenario.label}: в «Операциях» нет такой операции в таблице: "
                    + ", ".join(unknown)
                    + "."
                )
        report.scenarios.append(scenario)
        if not scenario.id:
            report.problems.append(f"Строка {scenario.line} таблицы сценариев: не заполнен ID.")
        elif scenario.id in seen:
            report.problems.append(f"{scenario.label}: ID повторяется.")
        seen.add(scenario.id)
    if not any(not scenario.rule and scenario.id for scenario in report.scenarios):
        report.problems.append(
            "Нет позитивного сценария: нужен успешный путь с прочерком в колонке «Правило»."
        )
    for rule in report.rules:
        if rule not in report.covered_rules:
            report.problems.append(
                f"Нет сценария на нарушение правила {rule}: "
                "нужен негативный сценарий с этим номером."
            )


def check(
    text: str,
    *,
    rules: tuple[str, ...] = DEFAULT_RULES,
    min_operations: int = DEFAULT_MIN_OPERATIONS,
) -> Report:
    report = Report(rules=rules)
    text = strip_comments(text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n"))
    lines = text.split("\n")
    structure = parse_markdown(lines)
    headings, tables, fenced = structure.headings, structure.tables, structure.fenced
    report.filled_lines = sum(1 for line in lines if line.strip())
    report.chars = len(re.sub(r"\s+", "", text))

    bodies: dict[str, range] = {}
    for title in SECTIONS:
        found = [heading for heading in headings if normalize(heading.title) == normalize(title)]
        report.sections[title] = bool(found)
        if not found:
            report.problems.append(f"Нет раздела «{title}».")
            continue
        first = found[0]
        if len(found) > 1:
            numbers = ", ".join(str(heading.line) for heading in found)
            report.problems.append(
                f"Раздел «{title}» встречается несколько раз (строки {numbers}). Оставьте один."
            )
        end = next(
            (h.line for h in headings if h.line > first.line and h.level <= first.level),
            len(lines) + 1,
        )
        bodies[title] = range(first.line + 1, end)

    for title, body in bodies.items():
        placeholders = [
            number for number in body if number not in fenced and PLACEHOLDER in lines[number - 1]
        ]
        if placeholders:
            shown = ", ".join(str(number) for number in placeholders[:5])
            if len(placeholders) > 5:
                shown += "…"
            word = "строка" if len(placeholders) == 1 else "строки"
            report.problems.append(
                f"В разделе «{title}» осталась незаполненная заглушка {{{{…}}}} ({word} {shown})."
            )
    for title in FREE_FORM_SECTIONS:
        body = bodies.get(title)
        if body is None:
            continue
        content = "".join(lines[number - 1] for number in body if number not in fenced)
        if len(re.sub(r"[\s|#*-]", "", content)) < MIN_SECTION_CHARS:
            report.problems.append(f"Раздел «{title}» пуст или почти пуст.")

    body = bodies.get("Контракты API")
    known: set[str] = set()
    if body is not None:
        table = find_table(tables, body, ("метод", "путь"))
        if table is None:
            report.problems.append(
                "В разделе «Контракты API» нет таблицы операций. "
                f"Образец заголовка: {OPERATION_HEADER}"
            )
        else:
            known = read_operations(table, lines, structure, body, report, min_operations)

    body = bodies.get("Сценарии проверки")
    if body is not None:
        table = find_table(tables, body, ("правило", "ожидаемый результат"))
        if table is None:
            report.problems.append(
                "В разделе «Сценарии проверки» нет таблицы сценариев. "
                f"Образец заголовка: {SCENARIO_HEADER}"
            )
        else:
            read_scenarios(table, known, report)
    return report


def facts(report: Report, name: str) -> str:
    """Разобранные таблицы для промпта бота: модель получает факты, а не пересказ."""
    out = [
        f"- Документ: {name}; непустых строк: {report.filled_lines}; знаков без пробелов: {report.chars}",
        "- Разделы: "
        + "; ".join(
            f"«{title}» — {'есть' if present else 'нет'}"
            for title, present in report.sections.items()
        ),
        f"- Операций в таблице: {len(report.operations)}",
    ]
    out += [
        f"  - {item.id or '?'} {item.method} {item.path}: успех {item.success or '?'}; "
        f"ошибки: {item.errors or '—'}; блоков кода в примере: {item.examples}"
        for item in report.operations
    ]
    untitled = [item.id for item in report.scenarios if item.id and not item.rule]
    out.append(
        f"- Сценариев: {len(report.scenarios)}, из них без номера правила: {len(untitled)} "
        f"({', '.join(untitled) or '—'})"
    )
    for rule in (*report.rules, *sorted(report.covered_rules - set(report.rules))):
        ids = [item.id for item in report.scenarios if item.id and rule in item.rules]
        out.append(f"  - {rule}: {', '.join(ids) or 'нет сценария'}")
    out.append(
        "- Замечаний проверки структуры: "
        + ("нет" if not report.problems else str(len(report.problems)))
    )
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description="Проверить структуру документа проектирования.")
    parser.add_argument(
        "document", type=Path, help="путь к документу, например docs/design/departments.md"
    )
    parser.add_argument("--facts", action="store_true", help="вывести разобранные таблицы для бота")
    parser.add_argument(
        "--rules", default=",".join(DEFAULT_RULES), help="номера правил через запятую"
    )
    parser.add_argument("--min-operations", type=int, default=DEFAULT_MIN_OPERATIONS)
    args = parser.parse_args(argv)
    if not args.document.exists():
        print(
            f"Документ проектирования не найден: {args.document}. "
            f"Скопируйте {TEMPLATE} в этот путь и заполните."
        )
        return 2
    try:
        text = args.document.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        print(f"Документ не прочитан: {args.document}: {error}", file=sys.stderr)
        return 2
    rules = tuple(rule.strip().upper() for rule in args.rules.split(",") if rule.strip())
    report = check(text, rules=rules, min_operations=args.min_operations)
    if args.facts:
        # Режим фактов для бота: код возврата говорит только о том, что документ прочитан.
        print(facts(report, args.document.as_posix()))
        return 0
    if report.problems:
        print(f"Документ проектирования не проходит проверку: {args.document}")
        for number, problem in enumerate(report.problems[:MAX_REPORTED], start=1):
            print(f" {number}. {problem}")
        if len(report.problems) > MAX_REPORTED:
            print(f" … и ещё {len(report.problems) - MAX_REPORTED}.")
        print(f"Образец документа: {TEMPLATE}")
        return 1
    print(
        f"Документ в порядке: операций {len(report.operations)}, сценариев {len(report.scenarios)}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
