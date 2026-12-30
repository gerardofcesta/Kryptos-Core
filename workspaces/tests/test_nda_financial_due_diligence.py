"""Tests for KRYPTOS_PROMPT_FIREWALL env alias and offline M&A Financial Due Diligence example."""

from __future__ import annotations

import importlib.util
import pathlib
import sys
from types import ModuleType
from typing import Any

import pytest

from workspaces.local_llm_core.prompt_firewall import is_prompt_firewall_enabled

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "examples" / "financial-due-diligence" / "run_nda_due_diligence.py"


def test_kryptos_prompt_firewall_env_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LOCAL_LLM_PROMPT_FIREWALL", raising=False)
    monkeypatch.setenv("KRYPTOS_PROMPT_FIREWALL", "1")
    assert is_prompt_firewall_enabled(None) is True
    assert is_prompt_firewall_enabled("false") is False


IMN_FILE = "01_Industrie_Meccaniche_Nord_FY2025_Report.md"


def _load_example() -> ModuleType:
    spec = importlib.util.spec_from_file_location("run_nda_due_diligence", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _run_with_edited_filing(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, old: str, new: str
) -> dict[str, Any]:
    """Run the audit on a copy of the filings where one passage of the target's report was changed."""
    mod = _load_example()
    for source in mod.FILINGS_DIR.glob("*.md"):
        text = source.read_text(encoding="utf-8")
        if source.name == IMN_FILE:
            assert old in text
            text = text.replace(old, new)
        (tmp_path / source.name).write_text(text, encoding="utf-8")
    monkeypatch.setattr(mod, "FILINGS_DIR", tmp_path)
    return mod.run_audit()


def test_nda_financial_due_diligence_end_to_end(tmp_path: pathlib.Path) -> None:
    mod = _load_example()

    memo_out = tmp_path / "audit_memo.md"
    report = mod.run_audit(write_memo_path=memo_out)

    assert report["ok"] is True
    assert report["residual_hits_after_wipe"] == 0
    assert report["filing_redactions"]["iban"] >= 1
    assert report["filing_redactions"]["codice_fiscale"] >= 1
    assert report["filing_redactions"]["email"] >= 2
    assert report["prompt_redactions"]["iban"] == 1
    assert memo_out.is_file()
    memo_txt = memo_out.read_text(encoding="utf-8")
    assert "EUR 28.2M" in memo_txt
    assert "EUR 59.2M" in memo_txt
    assert "[REDACTED:IBAN]" in memo_txt
    assert "IT60X0542811101000000123456" not in memo_txt.split("Sanitized Prompt")[1]


def test_every_value_is_found_on_the_page_it_cites() -> None:
    report = _load_example().run_audit()

    assert report["missing"] == []
    pages = {
        (name, key): finding["citation"].rsplit("p.", 1)[1].rstrip("]")
        for name, group in report["findings"].items()
        for key, finding in group.items()
    }
    assert pages["imn", "revenue"] == "1"
    assert pages["imn", "coc_loan"] == "2"
    assert pages["imn", "tax_unprovided"] == "3"
    assert pages["apex", "net_debt"] == "2"
    assert pages["apex", "leverage"] == "2"
    assert pages["apex", "leverage_cap"] == "2"


def test_published_sample_is_what_the_script_produces() -> None:
    report = _load_example().run_audit()
    sample = (SCRIPT_PATH.parent / "sample_output_audit_memo.md").read_text(encoding="utf-8")
    assert report["memo_markdown"] == sample


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("| 136.0 | **148.4** |", "| 136.0 | **151.7** |", "EUR 151.7M"),
        ("**15 Business Days**", "**20 Business Days**", "20 Business Days"),
        ("**34.2% of FY2025", "**41.5% of FY2025", "**41.5%** of revenue"),
        ("**EUR 1.25M as unprovided", "**EUR 0.95M as unprovided", "EUR 0.95M unprovided"),
    ],
)
def test_memo_follows_the_filing(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, old: str, new: str, expected: str
) -> None:
    report = _run_with_edited_filing(tmp_path, monkeypatch, old, new)
    assert expected in report["memo_markdown"]


@pytest.mark.parametrize(
    ("old", "key", "stale"),
    [
        ("| **Consolidated Revenue** | 136.0 | **148.4** | +9.1% |\n", "imn.revenue", "148.4"),
        (" within **15 Business Days**", "imn.coc_days", "15 Business Days"),
        ("**34.2% of FY2025 Consolidated Revenue**", "imn.top3_share", "34.2%"),
    ],
)
def test_removed_value_is_reported_as_not_found(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, old: str, key: str, stale: str
) -> None:
    report = _run_with_edited_filing(tmp_path, monkeypatch, old, "")
    assert key in report["missing"]
    assert "NOT FOUND" in report["memo_markdown"]
    assert stale not in report["memo_markdown"]


def test_live_llm_refuses_non_loopback_address() -> None:
    with pytest.raises(ValueError, match="loopback"):
        _load_example().run_audit(live_llm_url="https://api.example.com")
