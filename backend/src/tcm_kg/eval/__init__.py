"""临床问答与安全红线自动化评测模块（CI 门禁）。"""

from .runner import (
    CaseResult,
    EvalCase,
    EvalReport,
    InMemoryClinicalRepo,
    evaluate_case,
    load_golden_cases,
    run_eval_suite,
)

__all__ = [
    "CaseResult",
    "EvalCase",
    "EvalReport",
    "InMemoryClinicalRepo",
    "evaluate_case",
    "load_golden_cases",
    "run_eval_suite",
]
