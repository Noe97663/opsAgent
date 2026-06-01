"""Golden regression eval must pass for every case (Section 5.7 / 8.2)."""

from __future__ import annotations

from pathlib import Path

from opsagent.engine import metrics
from opsagent.registry import get_domain


def test_golden_eval_all_pass() -> None:
    pack = get_domain("finance_invoices")
    golden_dir = str(Path(pack.policy_corpus_path()).parent / "golden")
    report = metrics.run_golden_eval("finance_invoices", golden_dir)
    assert report.results, "expected golden cases"
    assert report.passed, "\n" + report.summary()


def test_golden_covers_all_disposition_classes() -> None:
    pack = get_domain("finance_invoices")
    golden_dir = Path(pack.policy_corpus_path()).parent / "golden"
    import json

    dispositions = {
        json.loads(f.read_text(encoding="utf-8"))["expected_disposition"]
        for f in golden_dir.glob("*.json")
    }
    assert {"approve", "reject", "request_info", "escalate"} <= dispositions
