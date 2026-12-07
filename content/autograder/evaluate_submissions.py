"""
evaluate_submissions.py

Create a single Excel workbook for grading CSV submissions exported by widgets.py.

The workbook contains:
    1) grades
    2) manual_grading
    3) summary
    4) code_tests          (only when code questions are present)

Main features
-------------
- Automatic grading from answer_key.csv
- Manual questions collected in one sheet
- Linked formulas from "grades" to "manual_grading"
- Editable cells highlighted automatically
- Formula cells locked and sheets protected
- Data validation so manual_score stays between 0 and max_points
- Detailed test-by-test report for code questions
- Choice between all-or-nothing and proportional code-test scoring
- Summary sheet with class statistics and grade distribution

WORKFLOW
========

1. The instructor answers the same notebook and exports:
       answer_key.csv

2. Students submit their CSV files into one directory:
       submissions/

3. Run:
       python evaluate_submissions.py submissions answer_key.csv --config grading_config.py

   This creates:
       grading_workbook.xlsx

4. Open the workbook, fill the "manual_score" cells in the "manual_grading"
   sheet, and save. The "grades" sheet will automatically show the manual
   question scores, final scores and percentages.

DEPENDENCIES
============
    pip install pandas numpy openpyxl
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
import math
import runpy
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill, Protection
from openpyxl.formatting.rule import FormulaRule
from openpyxl.workbook.properties import CalcProperties
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation


# =============================================================================
# PRIVATE CONFIGURATION LOADER
# =============================================================================


def load_grading_config(path: Path) -> dict[str, Any]:
    """Load a trusted instructor-owned Python configuration, never a submission."""
    if not path.is_file():
        raise FileNotFoundError(f"Grading configuration not found: {path}")
    config = runpy.run_path(str(path))
    questions = config.get("QUESTION_CONFIG")
    if not isinstance(questions, dict):
        raise ValueError("grading_config.py must define QUESTION_CONFIG as a dictionary")
    for qid, settings in questions.items():
        if not isinstance(qid, str) or not isinstance(settings, dict):
            raise ValueError("QUESTION_CONFIG must map question IDs to dictionaries")
        unknown = set(settings) - {"points", "rtol", "atol", "partial_credit",
                                   "mode", "test_scoring", "timeout", "tests"}
        if unknown:
            raise ValueError(f"{qid}: unknown settings: {sorted(unknown)}")
    return {
        "DEFAULT_POINTS": config.get("DEFAULT_POINTS", 1.0),
        "DEFAULT_RTOL": config.get("DEFAULT_RTOL", 1e-5),
        "DEFAULT_ATOL": config.get("DEFAULT_ATOL", 1e-8),
        "DEFAULT_CODE_TEST_SCORING": config.get("DEFAULT_CODE_TEST_SCORING", "all"),
        "DEFAULT_MANUAL_TYPES": config.get("DEFAULT_MANUAL_TYPES", {"manual_text"}),
        "QUESTION_CONFIG": questions,
    }


# =============================================================================
# CSV FORMAT
# =============================================================================

STANDARD_COLUMNS = {
    "question_id",
    "question_type",
    "answered",
    "answer",
    "exported_at_utc",
}

REQUIRED_COLUMNS = {
    "question_id",
    "question_type",
    "answered",
    "answer",
}


# =============================================================================
# BASIC HELPERS
# =============================================================================

def parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {
        "true", "1", "yes", "y", "si", "sí"
    }


def parse_answer(value: Any) -> Any:
    """Decode the JSON stored in the answer column."""
    if value is None:
        return None
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float, complex, np.number))
        and not isinstance(value, (bool, np.bool_))
    )


def numbers_close(
    student: Any,
    expected: Any,
    *,
    rtol: float,
    atol: float,
) -> bool:
    try:
        return bool(
            np.isclose(
                complex(student),
                complex(expected),
                rtol=rtol,
                atol=atol,
                equal_nan=True,
            )
        )
    except (TypeError, ValueError, OverflowError):
        return False


# =============================================================================
# ANSWER COMPARISON
# =============================================================================

def compare_values(
    student: Any,
    expected: Any,
    *,
    rtol: float,
    atol: float,
) -> bool:
    """
    Recursive comparison for JSON-compatible values.

    - numbers: tolerance-based
    - strings and booleans: exact
    - lists: same order
    - dictionaries: same keys
    """
    if is_number(student) and is_number(expected):
        return numbers_close(
            student,
            expected,
            rtol=rtol,
            atol=atol,
        )

    if isinstance(student, dict) and isinstance(expected, dict):
        if set(student) != set(expected):
            return False
        return all(
            compare_values(
                student[key],
                expected[key],
                rtol=rtol,
                atol=atol,
            )
            for key in expected
        )

    if isinstance(student, list) and isinstance(expected, list):
        if len(student) != len(expected):
            return False
        return all(
            compare_values(s, e, rtol=rtol, atol=atol)
            for s, e in zip(student, expected)
        )

    return student == expected


def compare_multiple_choice(student: Any, expected: Any) -> bool:
    """
    Compare checkbox-group answers.

    The order of sub-questions matters, but the order inside each selected list
    does not matter.
    """
    if not isinstance(student, list) or not isinstance(expected, list):
        return False
    if len(student) != len(expected):
        return False

    for s, e in zip(student, expected):
        if not isinstance(s, list) or not isinstance(e, list):
            return False
        if set(s) != set(e):
            return False

    return True


def compare_question(
    student: Any,
    expected: Any,
    *,
    question_type: str,
    rtol: float,
    atol: float,
) -> bool:
    if question_type == "multiple_choice":
        return compare_multiple_choice(student, expected)
    return compare_values(
        student,
        expected,
        rtol=rtol,
        atol=atol,
    )


def partial_fraction(
    student: Any,
    expected: Any,
    *,
    question_type: str,
    rtol: float,
    atol: float,
) -> float:
    """
    Fraction of correct top-level components for partial credit.
    """
    if question_type == "multiple_choice":
        if not isinstance(student, list) or not isinstance(expected, list):
            return 0.0
        if len(student) != len(expected) or not expected:
            return 0.0

        correct = 0
        for s, e in zip(student, expected):
            if isinstance(s, list) and isinstance(e, list) and set(s) == set(e):
                correct += 1
        return correct / len(expected)

    if isinstance(expected, dict):
        if not expected or not isinstance(student, dict):
            return 0.0
        correct = sum(
            key in student
            and compare_values(
                student[key],
                expected[key],
                rtol=rtol,
                atol=atol,
            )
            for key in expected
        )
        return correct / len(expected)

    if isinstance(expected, list):
        if not expected or not isinstance(student, list):
            return 0.0
        if len(student) != len(expected):
            return 0.0
        correct = sum(
            compare_values(s, e, rtol=rtol, atol=atol)
            for s, e in zip(student, expected)
        )
        return correct / len(expected)

    return float(
        compare_question(
            student,
            expected,
            question_type=question_type,
            rtol=rtol,
            atol=atol,
        )
    )


def question_settings(question_id: str, question_type: str,
                      grading_config: dict[str, Any]) -> dict[str, Any]:
    config = dict(grading_config["QUESTION_CONFIG"].get(question_id, {}))
    config.setdefault("points", grading_config["DEFAULT_POINTS"])
    config.setdefault("rtol", grading_config["DEFAULT_RTOL"])
    config.setdefault("atol", grading_config["DEFAULT_ATOL"])
    config.setdefault("partial_credit", False)

    if "mode" not in config:
        if question_type in grading_config["DEFAULT_MANUAL_TYPES"]:
            config["mode"] = "manual"
        elif question_type == "code":
            config["mode"] = "code"
        else:
            config["mode"] = "auto"

    config["mode"] = str(config["mode"]).strip().lower()
    if config["mode"] not in {"auto", "manual", "code"}:
        raise ValueError(f"{question_id}: invalid mode {config['mode']!r}")
    for field in ("points", "rtol", "atol"):
        value = float(config[field])
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"{question_id}: {field} must be finite and nonnegative")
        config[field] = value
    if not isinstance(config["partial_credit"], bool):
        raise ValueError(f"{question_id}: partial_credit must be True or False")
    if config["mode"] == "code":
        config.setdefault("test_scoring", grading_config["DEFAULT_CODE_TEST_SCORING"])
        config["test_scoring"] = str(config["test_scoring"]).strip().lower()
        if config["test_scoring"] not in {"all", "proportional"}:
            raise ValueError(f"{question_id}: test_scoring must be 'all' or 'proportional'")
        timeout = float(config.get("timeout", 3))
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError(f"{question_id}: timeout must be finite and positive")
        config["timeout"] = timeout
        tests = normalize_code_tests(config)
        if not tests or any(not t["code"].strip() for t in tests):
            raise ValueError(f"{question_id}: configure nonempty code tests or use mode='manual'")
        for test in tests:
            compile(test["code"], f"{question_id}: {test['name']}", "exec")
    return config


# =============================================================================
# OPTIONAL CODE EVALUATION
# =============================================================================

def normalize_code_tests(
    settings: dict[str, Any],
) -> list[dict[str, str]]:
    """Normalize string or named-dictionary code tests."""
    normalized = []

    for index, test in enumerate(settings.get("tests", []), start=1):
        if isinstance(test, str):
            normalized.append({
                "name": f"Test {index}",
                "code": test,
            })
        elif isinstance(test, dict) and "code" in test:
            normalized.append({
                "name": str(test.get("name", f"Test {index}")),
                "code": str(test["code"]),
            })
        else:
            raise ValueError(
                "Each code test must be a string or a dictionary "
                "with at least a 'code' field."
            )

    return normalized


def run_one_code_test(
    student_code: str,
    test_code: str,
    *,
    timeout: float,
) -> tuple[bool, str, str]:
    """
    Run one code test in a fresh Python subprocess.

    Returns:
        passed, status, diagnostic

    Status is PASS, FAIL, ERROR or TIMEOUT.
    This protects the batch process from ordinary crashes/infinite loops,
    but it is not a security sandbox against deliberately malicious code.
    """
    program = (
        "import math\n"
        "import numpy as np\n\n"
        "# ===== STUDENT CODE =====\n"
        f"{student_code}\n\n"
        "# ===== INSTRUCTOR TEST =====\n"
        f"{test_code}\n"
    )

    try:
        with tempfile.TemporaryDirectory(prefix="sl_code_test_") as tmp:
            test_file = Path(tmp) / "test_submission.py"
            test_file.write_text(program, encoding="utf-8")

            result = subprocess.run(
                [sys.executable, "-I", str(test_file)],
                cwd=tmp,
                capture_output=True,
                text=True,
                timeout=timeout,
            )

    except subprocess.TimeoutExpired:
        return False, "TIMEOUT", f"Exceeded {timeout} s"

    except Exception as exc:
        return False, "ERROR", f"{type(exc).__name__}: {exc}"

    if result.returncode == 0:
        return True, "PASS", ""

    message = (
        result.stderr
        or result.stdout
        or "Code test failed"
    ).strip()

    status = "FAIL" if "AssertionError" in message else "ERROR"
    return False, status, message[-1500:]


def grade_code(
    student_code: Any,
    settings: dict[str, Any],
) -> tuple[float, str, list[dict[str, Any]]]:
    """
    Grade a code answer and return test-level results.

    test_scoring="all":
        award full question credit only if every test passes.

    test_scoring="proportional":
        award a fraction equal to passed_tests / total_tests.
    """
    tests = normalize_code_tests(settings)
    timeout = float(settings.get("timeout", 3))
    scoring = str(
        settings.get("test_scoring", "all")
    ).strip().lower()

    if scoring not in {"all", "proportional"}:
        raise ValueError(
            "test_scoring must be 'all' or 'proportional'."
        )

    if not tests:
        return 0.0, "No code tests configured", [{
            "test_index": "",
            "test_name": "",
            "test_code": "",
            "passed": False,
            "status": "NO_TESTS",
            "diagnostic": "No code tests configured",
        }]

    if not isinstance(student_code, str) or not student_code.strip():
        results = []
        for index, test in enumerate(tests, start=1):
            results.append({
                "test_index": index,
                "test_name": test["name"],
                "test_code": test["code"],
                "passed": False,
                "status": "NOT_RUN",
                "diagnostic": "No code submitted",
            })
        return 0.0, "No code submitted", results

    results = []
    passed_count = 0

    for index, test in enumerate(tests, start=1):
        passed, status, diagnostic = run_one_code_test(
            student_code,
            test["code"],
            timeout=timeout,
        )

        if passed:
            passed_count += 1

        results.append({
            "test_index": index,
            "test_name": test["name"],
            "test_code": test["code"],
            "passed": passed,
            "status": status,
            "diagnostic": diagnostic,
        })

    total_tests = len(tests)

    if scoring == "all":
        fraction = 1.0 if passed_count == total_tests else 0.0
    else:
        fraction = passed_count / total_tests

    diagnostic = (
        f"{passed_count}/{total_tests} tests passed; scoring={scoring}"
    )

    return fraction, diagnostic, results


# =============================================================================
# LOADING
# =============================================================================

def load_csv(path: Path) -> pd.DataFrame:
    df = pd.read_csv(
        path,
        dtype=str,
        keep_default_na=False,
    )

    missing = REQUIRED_COLUMNS - set(df.columns)
    if missing:
        raise ValueError(
            "Missing required columns: " + ", ".join(sorted(missing))
        )

    if df["question_id"].duplicated().any():
        duplicates = sorted(
            df.loc[
                df["question_id"].duplicated(),
                "question_id",
            ].unique()
        )
        raise ValueError(
            "Duplicated question_id values: " + ", ".join(duplicates)
        )

    return df


def one_metadata_value(df: pd.DataFrame, column: str) -> str:
    if column not in df.columns:
        return ""

    values = [
        str(value).strip()
        for value in df[column].tolist()
        if str(value).strip()
    ]
    unique = list(dict.fromkeys(values))

    if not unique:
        return ""
    if len(unique) > 1:
        raise ValueError(
            f"Inconsistent metadata in column {column!r}: {unique}"
        )

    return unique[0]


def metadata_columns(df: pd.DataFrame) -> list[str]:
    return [
        column
        for column in df.columns
        if column not in STANDARD_COLUMNS
    ]


def build_answer_key(df: pd.DataFrame) -> dict[str, dict[str, Any]]:
    key = {}

    for _, row in df.iterrows():
        question_id = str(row["question_id"])
        key[question_id] = {
            "question_type": str(row["question_type"]),
            "answer": parse_answer(row["answer"]),
        }

    return key


# =============================================================================
# ONE SUBMISSION
# =============================================================================

def grade_one_submission(
    submission_path: Path,
    *,
    answer_key: dict[str, dict[str, Any]],
    question_order: list[str],
    expected_assignment_id: str,
    expected_assignment_version: str,
    key_metadata_columns: list[str],
    settings_by_question: dict[str, dict[str, Any]],
) -> tuple[
    dict[str, Any],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    df = load_csv(submission_path)

    assignment_id = one_metadata_value(df, "assignment_id")
    assignment_version = one_metadata_value(df, "assignment_version")

    if expected_assignment_id and assignment_id != expected_assignment_id:
        raise ValueError(
            f"assignment_id={assignment_id!r}; expected {expected_assignment_id!r}"
        )

    if expected_assignment_version and assignment_version != expected_assignment_version:
        raise ValueError(
            "assignment_version="
            f"{assignment_version!r}; expected {expected_assignment_version!r}"
        )

    report: dict[str, Any] = {
        "submission_file": submission_path.name,
        "status": "GRADED",
    }

    all_metadata = list(dict.fromkeys(key_metadata_columns + metadata_columns(df)))
    for column in all_metadata:
        report[column] = one_metadata_value(df, column)

    submitted = {
        str(row["question_id"]): row
        for _, row in df.iterrows()
    }

    automatic_score = 0.0
    automatic_max = 0.0
    manual_max = 0.0
    manual_rows: list[dict[str, Any]] = []
    code_test_rows: list[dict[str, Any]] = []
    warnings = []

    extra = sorted(set(submitted) - set(answer_key))
    if extra:
        warnings.append("extra questions ignored: " + ", ".join(extra))

    for question_id in question_order:
        expected_info = answer_key[question_id]
        expected_type = expected_info["question_type"]
        expected_answer = expected_info["answer"]

        settings = settings_by_question[question_id]
        points = float(settings["points"])
        mode = str(settings["mode"]).lower()

        student_row = submitted.get(question_id)

        if student_row is None:
            student_answer = None
            answered = False
            submitted_type = ""
        else:
            student_answer = parse_answer(student_row["answer"])
            answered = parse_bool(student_row["answered"])
            submitted_type = str(student_row["question_type"])

        if submitted_type and submitted_type != expected_type:
            warnings.append(
                f"{question_id}: type={submitted_type!r}; expected {expected_type!r}"
            )

        if mode == "manual":
            manual_max += points
            report[question_id] = ""

            manual_entry = {
                key: report.get(key, "")
                for key in all_metadata
            }
            manual_entry.update(
                {
                    "submission_file": submission_path.name,
                    "question_id": question_id,
                    "question_type": expected_type,
                    "answer": json.dumps(student_answer, ensure_ascii=False),
                    "answered": answered,
                    "max_points": points,
                    "manual_score": "",
                    "comment": "",
                }
            )
            manual_rows.append(manual_entry)
            continue

        automatic_max += points

        if mode == "code":
            fraction, diagnostic, test_results = grade_code(
                student_answer if answered else None,
                settings,
            )
            score = points * fraction

            valid_test_results = [
                result
                for result in test_results
                if result["status"] != "NO_TESTS"
            ]
            passed_tests = sum(
                bool(result["passed"])
                for result in valid_test_results
            )
            total_tests = len(valid_test_results)

            for result in test_results:
                code_entry = {
                    key: report.get(key, "")
                    for key in all_metadata
                }
                code_entry.update({
                    "submission_file": submission_path.name,
                    "question_id": question_id,
                    "question_type": expected_type,
                    "question_points": points,
                    "question_score": round(float(score), 6),
                    "test_scoring": settings["test_scoring"],
                    "passed_tests": passed_tests,
                    "total_tests": total_tests,
                    **result,
                })
                code_test_rows.append(code_entry)

        elif not answered:
            score = 0.0
            diagnostic = "UNANSWERED"

        elif mode == "auto":
            rtol = float(settings["rtol"])
            atol = float(settings["atol"])

            if settings["partial_credit"]:
                fraction = partial_fraction(
                    student_answer,
                    expected_answer,
                    question_type=expected_type,
                    rtol=rtol,
                    atol=atol,
                )
                score = points * fraction
            else:
                correct = compare_question(
                    student_answer,
                    expected_answer,
                    question_type=expected_type,
                    rtol=rtol,
                    atol=atol,
                )
                score = points if correct else 0.0

            diagnostic = ""

        else:
            raise ValueError(
                f"{question_id}: unknown grading mode {mode!r}"
            )

        score = float(score)
        automatic_score += score
        report[question_id] = score

        if diagnostic:
            warnings.append(f"{question_id}: {diagnostic}")

    total_max = automatic_max + manual_max

    report["automatic_score"] = automatic_score
    report["automatic_max"] = automatic_max
    report["manual_pending_points"] = manual_max
    report["max_score"] = total_max
    report["final_score"] = ""
    report["percentage"] = ""
    report["warnings"] = " | ".join(warnings)

    return report, manual_rows, code_test_rows


# =============================================================================
# BATCH GRADING
# =============================================================================

def grade_directory(
    submissions_dir: Path,
    answer_key_path: Path,
    *,
    pattern: str = "*.csv",
    config_path: Path | None = None,
) -> tuple[
    pd.DataFrame,
    pd.DataFrame,
    pd.DataFrame,
    list[str],
]:
    key_df = load_csv(answer_key_path)
    answer_key = build_answer_key(key_df)
    question_order = list(answer_key.keys())
    if not question_order or any(not qid.strip() for qid in question_order):
        raise ValueError("The answer key must contain nonempty question IDs")
    grading_config = load_grading_config(
        Path(config_path) if config_path is not None else answer_key_path.parent / "grading_config.py"
    )
    unknown = set(grading_config["QUESTION_CONFIG"]) - set(answer_key)
    if unknown:
        raise ValueError(f"Unknown question IDs in grading_config.py: {sorted(unknown)}")
    settings_by_question = {
        qid: question_settings(qid, info["question_type"], grading_config)
        for qid, info in answer_key.items()
    }

    if sum(settings["points"] for settings in settings_by_question.values()) <= 0:
        raise ValueError("The activity must have positive maximum points")

    expected_assignment_id = one_metadata_value(key_df, "assignment_id")
    expected_assignment_version = one_metadata_value(
        key_df,
        "assignment_version",
    )
    key_meta = metadata_columns(key_df)
    report_fields = {"submission_file", "status", "grading_status",
        "error", "warnings", "automatic_score", "automatic_max", "manual_pending_points",
        "manual_pending_count", "manual_score", "max_score", "final_score", "percentage", "grade_10",
        "max_points", "comment", "manual_status", "test_index", "test_name", "test_code",
        "passed", "diagnostic", "question_points", "question_score", "test_scoring", "passed_tests", "total_tests"}
    reserved = set(question_order) | report_fields
    if set(key_meta) & reserved:
        raise ValueError(f"Reserved metadata fields: {sorted(set(key_meta) & reserved)}")
    if set(question_order) & report_fields:
        raise ValueError("Question IDs collide with report fields")

    files = sorted(
        path
        for path in submissions_dir.glob(pattern)
        if path.is_file() and path.resolve() != answer_key_path.resolve()
    )

    if not files:
        raise FileNotFoundError(
            f"No files matching {pattern!r} were found in {submissions_dir}"
        )

    # Check identities before running any student code. Do not select one
    # duplicate arbitrarily: exclude every conflicting submission.
    candidates = {}
    preflight_errors = {}
    metadata_by_file = {}
    for path in files:
        try:
            df = load_csv(path)
            if df.empty:
                raise ValueError("Empty submission")
            if set(metadata_columns(df)) & reserved:
                raise ValueError("Submission contains reserved metadata fields")
            meta = {c: one_metadata_value(df, c) for c in metadata_columns(df)}
            metadata_by_file[path] = meta
            for field, expected in (("assignment_id", expected_assignment_id),
                                    ("assignment_version", expected_assignment_version)):
                if expected and meta.get(field, "") != expected:
                    raise ValueError(f"{field} does not match the answer key")
            sid = meta.get("student_id", "").strip()
            if not sid:
                raise ValueError("Missing student_id (NIA)")
            candidates[path] = sid.casefold()
        except Exception as exc:
            preflight_errors[path] = str(exc)
    counts = Counter(candidates.values())
    for path, sid in candidates.items():
        if counts[sid] > 1:
            names = ", ".join(p.name for p, other in candidates.items() if other == sid)
            preflight_errors[path] = f"Duplicate student_id: {names}. Keep only the intended submission and rerun."

    grade_rows = []
    manual_rows = []
    code_test_rows = []

    for index, path in enumerate(files, start=1):
        print(f"[{index}/{len(files)}] {path.name} ... ", end="")

        try:
            if path in preflight_errors:
                raise ValueError(preflight_errors[path])
            report, pending, code_pending = grade_one_submission(
                path,
                answer_key=answer_key,
                question_order=question_order,
                expected_assignment_id=expected_assignment_id,
                expected_assignment_version=expected_assignment_version,
                key_metadata_columns=key_meta,
                settings_by_question=settings_by_question,
            )
            grade_rows.append(report)
            manual_rows.extend(pending)
            code_test_rows.extend(code_pending)

            print(
                f"{report['automatic_score']}/"
                f"{report['automatic_max']} automatic"
            )

        except Exception as exc:
            print("ERROR")
            grade_rows.append(
                {
                    **metadata_by_file.get(path, {}),
                    "submission_file": path.name,
                    "status": "ERROR",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )

    # Stable schema, including the case where every submission is invalid.
    grades_df = pd.DataFrame(grade_rows)
    meta = list(dict.fromkeys(key_meta + [c for m in metadata_by_file.values() for c in m]))
    headers = list(dict.fromkeys(["submission_file", "status", *meta, *question_order,
        "automatic_score", "automatic_max", "manual_pending_points", "max_score",
        "final_score", "percentage", "warnings", "error"]))
    grades_df = grades_df.reindex(columns=headers)
    manual_df = pd.DataFrame(manual_rows)
    code_tests_df = pd.DataFrame(code_test_rows)

    return grades_df, manual_df, code_tests_df, question_order


# =============================================================================
# EXCEL OUTPUT
# =============================================================================

HEADER_FILL = PatternFill(fill_type="solid", fgColor="D9EAF7")
EDITABLE_FILL = PatternFill(fill_type="solid", fgColor="FFF2CC")
LINKED_MANUAL_FILL = PatternFill(fill_type="solid", fgColor="E2F0D9")
FORMULA_FILL = PatternFill(fill_type="solid", fgColor="F2F2F2")
PASS_FILL = PatternFill(fill_type="solid", fgColor="E2F0D9")
FAIL_FILL = PatternFill(fill_type="solid", fgColor="FCE4D6")


def put_literal(cell, value):
    """Write untrusted CSV text as text, never as an Excel formula."""
    if pd.isna(value) or (isinstance(value, str) and value == ""):
        value = None
    if isinstance(value, str):
        value = ILLEGAL_CHARACTERS_RE.sub("\ufffd", value)
        cell.value = value
        cell.data_type = "s"
    else:
        cell.value = value


def write_dataframe_sheet(ws, df: pd.DataFrame) -> None:
    for col, header in enumerate(df.columns, 1):
        cell = ws.cell(1, col)
        put_literal(cell, header)
        cell.font = Font(bold=True)
        cell.fill = HEADER_FILL
    for ri, row in enumerate(df.itertuples(index=False, name=None), 2):
        for ci, value in enumerate(row, 1):
            put_literal(ws.cell(ri, ci), value)


def autosize_columns(ws, max_width: int = 40) -> None:
    for col in ws.iter_cols():
        width = max((len(str(c.value)) for c in col
                     if c.value is not None and c.data_type != "f"), default=0)
        ws.column_dimensions[col[0].column_letter].width = min(max(width + 2, 12), max_width)


def protect_sheet(ws, *, password: str = "") -> None:
    # True means the operation is prohibited, not permitted.
    ws.protection.sheet = True
    if password:
        ws.protection.password = password
    ws.protection.selectLockedCells = False
    ws.protection.selectUnlockedCells = False
    ws.protection.formatColumns = False
    ws.protection.formatRows = False
    ws.protection.formatCells = True
    ws.protection.autoFilter = False
    # Fixed row references: prohibit sorting and structural edits.
    for name in ("sort", "insertRows", "insertColumns", "deleteRows", "deleteColumns",
                 "insertHyperlinks", "objects", "scenarios", "pivotTables"):
        setattr(ws.protection, name, True)


def add_manual_score_validation(ws_manual) -> None:
    headers = [c.value for c in ws_manual[1]]
    score = get_column_letter(headers.index("manual_score") + 1)
    maximum = get_column_letter(headers.index("max_points") + 1)
    if ws_manual.max_row < 2:
        return
    dv = DataValidation(type="decimal", operator="between", formula1="0",
                        formula2=f"${maximum}2", allow_blank=True,
                        showErrorMessage=True, errorStyle="stop", showInputMessage=True)
    dv.errorTitle = "Invalid score"
    dv.error = "Enter a numeric score from 0 to max_points in this row."
    dv.promptTitle = "Manual score"
    dv.prompt = "Leave blank until corrected. Enter 0 for zero credit."
    ws_manual.add_data_validation(dv)
    dv.add(f"{score}2:{score}{ws_manual.max_row}")


def finish_table(ws):
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    autosize_columns(ws)
    protect_sheet(ws)


def status_colors(ws, col, start=2):
    if ws.max_row < start:
        return
    letter = get_column_letter(col)
    region = f"{letter}{start}:{letter}{ws.max_row}"
    for status, fill in (("COMPLETE", PASS_FILL), ("PENDING", EDITABLE_FILL),
                         ("INVALID", FAIL_FILL), ("ERROR", FAIL_FILL)):
        ws.conditional_formatting.add(region, FormulaRule(
            formula=[f'${letter}{start}="{status}"'], fill=fill))


def build_summary_sheet(wb, grades_headers, n_rows_grades, manual_rows_count):
    """Statistics only on completed grades; legacy Excel-compatible functions."""
    ws = wb.create_sheet("summary")
    h = {name: get_column_letter(i) for i, name in enumerate(grades_headers, 1)}
    last = max(2, n_rows_grades)
    def rng(name):
        return f"'grades'!${h[name]}$2:${h[name]}${last}"
    status, final, pct, grade = (rng(n) for n in ("grading_status", "final_score", "percentage", "grade_10"))
    auto = rng("automatic_score")
    labels = {
        1: "Class summary", 2: "Submissions", 3: "Finalized grades", 4: "Pending submissions",
        5: "Invalid manual scores (submissions)", 6: "Submission errors", 7: "Manual responses",
        8: "Manual responses pending / invalid", 9: "Average automatic score (all valid submissions)",
        11: "Final grades only", 12: "Average final score (points)", 13: "Population SD (points)",
        14: "Average grade (0-10)", 15: "Population SD (0-10)", 16: "Average percentage",
        17: "Population SD (percentage points)", 18: "Median grade (0-10)",
        19: "Minimum grade (0-10)", 20: "Maximum grade (0-10)", 22: "Pass statistics",
        23: "Passed (>= 5)", 24: "Failed (< 5)", 25: "Pass rate (%)", 27: "Grade interval",
    }
    for row, label in labels.items():
        ws.cell(row, 1, label)
    ws["B27"] = "Students"
    for r in (1, 11, 22, 27):
        for cell in ws[r][:2]:
            cell.font = Font(bold=True)
            cell.fill = HEADER_FILL
    formulas = {
        2: f'=COUNTA({rng("submission_file")})',
        3: f'=COUNTIF({status},"COMPLETE")',
        4: f'=COUNTIF({status},"PENDING")',
        5: f'=COUNTIF({status},"INVALID")',
        6: f'=COUNTIF({status},"ERROR")',
        8: f'=SUM({rng("manual_pending_count")})',
        9: f'=IFERROR(AVERAGE({auto}),"")',
        23: f'=COUNTIFS({status},"COMPLETE",{grade},">=5")',
        24: f'=COUNTIFS({status},"COMPLETE",{grade},"<5")',
        25: '=IF(B3>0,100*B23/B3,"")',
    }
    ws["B7"] = manual_rows_count
    for row, fn, source in ((12,"AVERAGE",final),(13,"STDEVP",final),
                            (14,"AVERAGE",grade),(15,"STDEVP",grade),
                            (16,"AVERAGE",pct),(17,"STDEVP",pct),
                            (18,"MEDIAN",grade),(19,"MIN",grade),(20,"MAX",grade)):
        # Incomplete and erroneous grades are empty strings, ignored by these functions.
        formulas[row] = f'=IF(B3>0,{fn}({source}),"")'
    for row, formula in formulas.items():
        ws.cell(row, 2, formula)
    for row in (9,12,13,14,15,16,17,18,19,20,25):
        ws.cell(row, 2).number_format = "0.00"
    for i in range(10):
        r = 28 + i
        ws.cell(r, 1, f"[{i}, {i+1}{']' if i == 9 else ')'}")
        upper = "<=10" if i == 9 else f"<{i+1}"
        ws.cell(r, 2, f'=COUNTIFS({status},"COMPLETE",{grade},">={i}",{grade},"{upper}")')
    chart = BarChart()
    chart.type = "col"
    chart.style = 10
    chart.title = "Distribution of finalized grades"
    chart.y_axis.title = "Number of students"
    chart.x_axis.title = "Grade (0-10)"
    chart.y_axis.scaling.min = 0
    chart.gapWidth = 12
    chart.height, chart.width = 9, 17
    chart.legend = None
    chart.add_data(Reference(ws, min_col=2, min_row=27, max_row=37), titles_from_data=True)
    chart.set_categories(Reference(ws, min_col=1, min_row=28, max_row=37))
    ws.add_chart(chart, "D2")
    ws.column_dimensions["A"].width = 53
    ws.column_dimensions["B"].width = 16
    ws.freeze_panes = "A2"
    protect_sheet(ws)


def build_workbook(grades_df, manual_df, code_tests_df, question_order, output_path):
    wb = Workbook()
    wb.calculation = CalcProperties(calcMode="auto", fullCalcOnLoad=True, forceFullCalc=True)
    ws_grades = wb.active
    ws_grades.title = "grades"
    ws_manual = wb.create_sheet("manual_grading")
    if manual_df.empty:
        manual_df = pd.DataFrame(columns=["submission_file", "question_id", "question_type",
            "answer", "answered", "max_points", "manual_score", "comment"])
    manual_df = manual_df.copy()
    manual_df["manual_status"] = ""
    write_dataframe_sheet(ws_manual, manual_df)
    mh = {c.value: c.column for c in ws_manual[1]}
    manual_refs = {}
    for r in range(2, ws_manual.max_row + 1):
        score = ws_manual.cell(r, mh["manual_score"])
        maximum = ws_manual.cell(r, mh["max_points"])
        state = ws_manual.cell(r, mh["manual_status"])
        sc, mx = score.coordinate, maximum.coordinate
        state.value = (f'=IFERROR(IF(ISBLANK({sc}),"PENDING",'
                       f'IF(AND(ISNUMBER({sc}),{sc}>=0,{sc}<={mx}),"COMPLETE","INVALID")),"INVALID")')
        for name in ("manual_score", "comment"):
            cell = ws_manual.cell(r, mh[name])
            cell.fill = EDITABLE_FILL
            cell.protection = Protection(locked=False)
        score.number_format = "0.00####"
        key = tuple(str(ws_manual.cell(r, mh[n]).value) for n in ("submission_file", "question_id"))
        if key in manual_refs:
            raise ValueError(f"Duplicate manual grading record: {key}")
        manual_refs[key] = tuple(f"'manual_grading'!{c.coordinate}" for c in (score, maximum, state))
    add_manual_score_validation(ws_manual)
    status_colors(ws_manual, mh["manual_status"])
    finish_table(ws_manual)
    for name in ("answer", "comment"):
        col = mh[name]
        ws_manual.column_dimensions[get_column_letter(col)].width = 64 if name == "answer" else 40
        for r in range(2, ws_manual.max_row + 1):
            ws_manual.cell(r, col).alignment = Alignment(wrap_text=True, vertical="top")
            ws_manual.row_dimensions[r].height = 48

    grades_df = grades_df.copy()
    for name in ("manual_pending_count", "manual_score", "grade_10", "grading_status"):
        grades_df[name] = ""
    write_dataframe_sheet(ws_grades, grades_df)
    headers = list(grades_df.columns)
    gh = {c.value: c.column for c in ws_grades[1]}
    for r, record in enumerate(grades_df.to_dict("records"), 2):
        def cell(name):
            return ws_grades.cell(r, gh[name])
        def ref(name):
            return cell(name).coordinate
        if record["status"] != "GRADED":
            cell("grading_status").value = "ERROR"
            continue
        pending_terms, invalid_terms, point_terms, manual_terms = [], [], [], []
        for qid in question_order:
            m = manual_refs.get((record["submission_file"], qid))
            if m:
                score, maximum, state = m
                cell(qid).value = f'=IF({state}="COMPLETE",{score},"")'
                cell(qid).fill = LINKED_MANUAL_FILL
                pending_terms.append(f'IF({state}="COMPLETE",0,1)')
                invalid_terms.append(f'IF({state}="INVALID",1,0)')
                point_terms.append(f'IF({state}="COMPLETE",0,{maximum})')
                manual_terms.append(ref(qid))
            cell(qid).number_format = "0.00####"
        def sum_formula(terms):
            return '=SUM(' + ','.join(terms) + ')' if terms else '=0'
        cell("manual_pending_count").value = sum_formula(pending_terms)
        cell("manual_pending_points").value = sum_formula(point_terms)
        cell("manual_score").value = sum_formula(manual_terms)
        invalid = sum_formula(invalid_terms)[1:]
        cell("grading_status").value = f'=IF({invalid}>0,"INVALID",IF({ref("manual_pending_count")}>0,"PENDING","COMPLETE"))'
        total = sum_formula([ref(qid) for qid in question_order])[1:]
        cell("final_score").value = f'=IF({ref("grading_status")}="COMPLETE",{total},"")'
        cell("percentage").value = f'=IF({ref("grading_status")}="COMPLETE",MIN(100,100*{ref("final_score")}/{ref("max_score")}),"")'
        cell("grade_10").value = f'=IF({ref("grading_status")}="COMPLETE",MIN(10,10*{ref("final_score")}/{ref("max_score")}),"")'
        for name in ("manual_pending_count", "manual_pending_points", "manual_score", "final_score", "percentage", "grade_10", "grading_status"):
            cell(name).fill = FORMULA_FILL
            if name not in ("manual_pending_count", "grading_status"):
                cell(name).number_format = "0.00"
    status_colors(ws_grades, gh["grading_status"])
    finish_table(ws_grades)
    # Keep summary third, regardless of optional code audit sheet.
    build_summary_sheet(wb, headers, ws_grades.max_row, max(ws_manual.max_row - 1, 0))
    if not code_tests_df.empty:
        ws_code = wb.create_sheet("code_tests")
        write_dataframe_sheet(ws_code, code_tests_df)
        ch = {c.value: c.column for c in ws_code[1]}
        for r in range(2, ws_code.max_row + 1):
            c = ws_code.cell(r, ch["status"])
            c.fill = PASS_FILL if c.value == "PASS" else FAIL_FILL
        finish_table(ws_code)
        for name, width in (("test_code", 55), ("diagnostic", 70)):
            if name in ch:
                ws_code.column_dimensions[get_column_letter(ch[name])].width = width
                for r in range(2, ws_code.max_row + 1):
                    ws_code.cell(r, ch[name]).alignment = Alignment(wrap_text=True, vertical="top")
                    ws_code.row_dimensions[r].height = 45
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output_path)
    return output_path


# =============================================================================
# COMMAND LINE
# =============================================================================

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Evaluate CSV files exported by widgets.py and create a single "
            "Excel workbook with automatic and manual grading."
        )
    )

    parser.add_argument(
        "submissions",
        type=Path,
        help="Submission directory, or private activity directory when answer_key is omitted.",
    )

    parser.add_argument(
        "answer_key",
        type=Path,
        nargs="?",
        help="Instructor CSV; omit to use an activity directory with answer_key.csv and submissions/.",
    )

    parser.add_argument(
        "--config",
        type=Path,
        help="Private grading_config.py (default: next to answer_key.csv).",
    )

    parser.add_argument(
        "--pattern",
        default="*.csv",
        help="Submission filename pattern. Default: *.csv",
    )

    parser.add_argument(
        "--output",
        type=Path,
        help="Output workbook (default: grading_workbook.xlsx in current directory, or activity directory in single-argument mode).",
    )

    parser.add_argument("--overwrite", action="store_true",
                        help="Replace an existing workbook (manual corrections will be lost).")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if args.answer_key is None:
        activity_dir = args.submissions.resolve()
        submissions_dir = activity_dir / "submissions"
        answer_key_path = activity_dir / "answer_key.csv"
        default_output = activity_dir / "grading_workbook.xlsx"
    else:
        submissions_dir = args.submissions.resolve()
        answer_key_path = args.answer_key.resolve()
        default_output = Path("grading_workbook.xlsx")
    output_path = (args.output or default_output).resolve()
    config_path = (args.config or answer_key_path.parent / "grading_config.py").resolve()

    if not submissions_dir.is_dir():
        print(
            f"ERROR: submissions directory does not exist: {submissions_dir}",
            file=sys.stderr,
        )
        return 1

    if not answer_key_path.is_file():
        print(
            f"ERROR: answer key does not exist: {answer_key_path}",
            file=sys.stderr,
        )
        return 1

    if output_path.exists() and not args.overwrite:
        print(f"ERROR: {output_path} already exists. Choose another --output or use --overwrite (loses manual grading).", file=sys.stderr)
        return 1

    try:
        grades_df, manual_df, code_tests_df, question_order = grade_directory(
            submissions_dir,
            answer_key_path,
            pattern=args.pattern,
            config_path=config_path,
        )

        build_workbook(
            grades_df,
            manual_df,
            code_tests_df,
            question_order,
            output_path,
        )

    except Exception as exc:
        print(
            f"ERROR: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1

    graded = int((grades_df.get("status") == "GRADED").sum()) if "status" in grades_df.columns else 0
    errors = int((grades_df.get("status") == "ERROR").sum()) if "status" in grades_df.columns else 0

    print()
    print("=" * 64)
    print("EVALUATION COMPLETE")
    print("=" * 64)
    print(f"Submissions      : {len(grades_df)}")
    print(f"Graded           : {graded}")
    print(f"Errors           : {errors}")
    print(f"Manual responses : {len(manual_df)}")
    print(f"Code test rows   : {len(code_tests_df)}")
    print(f"Configuration    : {config_path}")
    print(f"Workbook         : {output_path}")

    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
