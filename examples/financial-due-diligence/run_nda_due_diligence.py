#!/usr/bin/env python3
"""Offline due diligence demo on two synthetic filings: redaction, rule-based extraction, page citations.

The companies, figures and identifiers in `filings/` are invented for this example.

1. Runs the deterministic prompt firewall (`redact_text`) on each filing, masking IBANs, Italian tax IDs
   (`Codice Fiscale`) and email addresses before anything else reads the text.
2. Indexes the redacted filings in the RAM-only Ghost RAG (as in-memory PDFs when PyMuPDF is installed).
3. Reads each figure with regular expressions written for these two layouts and cites the page where it was
   found. A missing figure is printed as `NOT FOUND`: there are no preset or fallback values.
4. Prints the memo. No AI model is called unless `--live-llm` is passed (loopback addresses only), which
   appends commentary from your local model.
5. Clears the in-memory index and checks that a query no longer returns anything.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from workspaces.local_llm_core.prompt_firewall import redact_text
from workspaces.local_llm_core.rag.store import get_rag_manager
from workspaces.local_llm_core.runtime_state import read_token_for_url

EXAMPLE_DIR = pathlib.Path(__file__).resolve().parent
FILINGS_DIR = EXAMPLE_DIR / "filings"
COLLECTION_ID = "nda-merger-mercury"
NOT_FOUND = "NOT FOUND"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _build_pdf_bytes_if_available(markdown_text: str) -> tuple[bytes, bool]:
    """Render <!-- PAGE N --> split sections into an in-memory multi-page PDF if PyMuPDF is installed."""
    pages = re.split(r"<!--\s*PAGE\s+\d+\s*-->", markdown_text)
    if len(pages) > 1:
        header = pages[0].strip()
        page_bodies = [f"{header}\n\n{p.strip()}" if idx == 0 else p.strip() for idx, p in enumerate(pages[1:])]
    else:
        page_bodies = [markdown_text]

    try:
        try:
            import pymupdf as fitz  # type: ignore[import-not-found]
        except ImportError:
            import fitz  # type: ignore[no-redef]

        doc = fitz.open()
        for body in page_bodies:
            page = doc.new_page(width=595, height=842)  # A4 portrait
            rect = fitz.Rect(36, 36, 559, 806)
            page.insert_textbox(rect, body, fontsize=8.5, fontname="helv")
        raw_pdf = doc.tobytes()
        doc.close()
        return raw_pdf, True
    except ImportError:
        return markdown_text.encode("utf-8"), False


def _split_pages(markdown_text: str) -> list[str]:
    """Return the whitespace-normalized text of each `<!-- PAGE N -->` section (page 1 includes the header)."""
    parts = re.split(r"<!--\s*PAGE\s+\d+\s*-->", markdown_text)
    pages = [parts[0] + parts[1], *parts[2:]] if len(parts) > 1 else parts
    return [re.sub(r"\s+", " ", page) for page in pages]


@dataclass(frozen=True)
class Finding:
    """A value read from one page of one filing, or an explicit miss. There is never a fallback value."""

    value: str | None = None
    citation: str | None = None

    def __str__(self) -> str:
        return self.value if self.value is not None else NOT_FOUND


def _find(pattern: str, document: str, pages: list[str]) -> Finding:
    """Search the pages in order and cite the page where the value was actually matched."""
    for number, text in enumerate(pages, start=1):
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return Finding(match.group(1).strip(), f"[{document} · p.{number}]")
    return Finding()


def _cite(*findings: Finding) -> str:
    """List every distinct source page behind a line of the memo."""
    sources = dict.fromkeys(f.citation for f in findings if f.citation)
    return " / ".join(f"`{source}`" for source in sources) or "`[no source]`"


def _row(label: str) -> str:
    """Regex prefix for a table row up to its FY2025 cell (the second numeric column)."""
    return rf"\|\s*\*\*{label}\*\*\s*\|[^|]*\|\s*"


# Rules written for the layout of the two synthetic filings in `filings/`: not a general-purpose extractor.
IMN_RULES = {
    "revenue": _row("Consolidated Revenue") + r"\*\*([\d.]+)\*\*",
    "revenue_yoy": _row("Consolidated Revenue") + r"[^|]*\|\s*([+-][\d.]+%)",
    "ebitda": _row("Adjusted EBITDA") + r"\*\*([\d.]+)\*\*",
    "margin": _row(r"Adjusted EBITDA Margin \(%\)") + r"\*\*([\d.]+%)\*\*",
    "net_debt": r"\*\*Net Financial Position \(PFN / Net Debt\)\*\*\s*\|\s*\*\*([\d.]+)\*\*",
    "leverage": r"Net Leverage ratio of ([\d.]+x)",
    "leverage_cap": r"must not exceed \*\*([\d.]+x)\*\*",
    "leverage_cap_next": r"stepping down to \*\*([\d.]+x)\*\*",
    "leverage_cap_next_date": r"stepping down to \*\*[\d.]+x\*\* from (\d{1,2} \w+ \d{4})",
    "coverage_floor": r"Net Cash Interest Expense must remain at or above \*\*([\d.]+x)\*\*",
    "coverage_actual": r"\(FY2025 actual: \*\*([\d.]+x)\*\*\)",
    "coc_threshold": r"acquisition of more than \*\*([\d.]+%) of voting share capital",
    "coc_rcf": r"mandatory cancellation of the EUR ([\d.]+M) RCF",
    "coc_loan": r"full prepayment of the EUR ([\d.]+M) Term Loan A",
    "coc_days": r"Term Loan A within \*\*(\d+ Business Days)\*\*",
    "coc_waiver": r"Majority Lenders \((>= [\d.]+%) commitments\)",
    "tax_challenged": r"challenging \*\*EUR ([\d.]+M)\*\*",
    "tax_provision": r"balance-sheet provision of EUR ([\d.]+M)",
    "tax_unprovided": r"\*\*EUR ([\d.]+M) as unprovided contingent tax exposure",
    "env_cap": r"capped contractually at \*\*EUR ([\d.]+M)\*\*",
    "env_expiry": r"capped contractually at \*\*EUR [\d.]+M\*\* expiring (\w+ \d{4})",
    "env_accrued": r"\(EUR ([\d.]+M) environmental reserve",
    "top3_share": r"account for \*\*([\d.]+%) of FY2025 Consolidated Revenue",
}
APEX_RULES = {
    "revenue": _row(r"Net Sales \(Revenue\)") + r"\*\*([\d.]+)\*\*",
    "revenue_yoy": _row(r"Net Sales \(Revenue\)") + r"[^|]*\|\s*([+-][\d.]+%)",
    "ebitda": _row("Adjusted EBITDA") + r"\*\*([\d.]+)\*\*",
    "margin": _row(r"Adjusted EBITDA Margin \(%\)") + r"\*\*([\d.]+%)\*\*",
    "net_debt": r"Net Financial Debt of USD ([\d.]+)M",
    "leverage": r"\(\*\*([\d.]+x) Adjusted EBITDA\*\*\)",
    "leverage_cap": r"\*\*<= ([\d.]+x) Adjusted EBITDA\*\*",
}


def _ask_local_model(base_url: str, model: str, context: str, task: str) -> str:
    """Ask the local model for commentary. The token is sent only to the running Kryptos Core gateway."""
    import httpx

    headers = {"X-Prompt-Firewall": "true"}
    token = read_token_for_url(base_url)
    if token:
        headers["X-Kryptos-Token"] = token
    system = "You are an M&A Financial Due Diligence analyst. Cite every figure with its [file · p.X] tag."
    payload = {
        "model": model,
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": f"Context:\n{context}\n\nTask: {task}"},
        ],
    }
    try:
        # The first request also loads the model into memory. A system proxy must never see the key or the text.
        with httpx.Client(timeout=300.0, trust_env=False) as client:
            resp = client.post(f"{base_url.rstrip('/')}/v1/chat/completions", headers=headers, json=payload)
    except httpx.HTTPError as exc:
        raise RuntimeError(f"No answer from {base_url} ({exc}). Is `kryptos-core serve --port 8787` running?") from exc
    if resp.status_code >= 400:
        raise RuntimeError(f"{base_url} answered {resp.status_code}: {resp.text[:400]}")
    return resp.json()["choices"][0]["message"]["content"]


def run_audit(
    *,
    write_memo_path: pathlib.Path | None = None,
    live_llm_url: str | None = None,
    live_llm_model: str = "auto",
) -> dict[str, Any]:
    if live_llm_url and urlsplit(live_llm_url).hostname not in LOOPBACK_HOSTS:
        raise ValueError("--live-llm accepts loopback addresses only (e.g. http://127.0.0.1:8787)")
    t0 = time.perf_counter()
    mgr = get_rag_manager()
    mgr.clear(mode="ghost", collection=COLLECTION_ID)

    filing_specs = [
        ("01_Industrie_Meccaniche_Nord_FY2025_Report.md", "IMN_FY2025_NDA_Report"),
        ("02_Apex_Precision_Systems_FY2025_10K_Excerpt.md", "Apex_FY2025_10K_Peer"),
    ]

    total_redactions: dict[str, int] = {"private_key": 0, "api_token": 0, "iban": 0, "codice_fiscale": 0, "email": 0}
    ingested_docs: list[dict[str, Any]] = []
    pages_by_doc: dict[str, list[str]] = {}

    for src_filename, doc_stem in filing_specs:
        raw_md = (FILINGS_DIR / src_filename).read_text(encoding="utf-8")
        sanitized_md, counts = redact_text(raw_md)
        for k, v in counts.items():
            total_redactions[k] = total_redactions.get(k, 0) + v

        payload_bytes, is_pdf = _build_pdf_bytes_if_available(sanitized_md)
        virtual_name = f"{doc_stem}.pdf" if is_pdf else f"{doc_stem}.md"
        pages_by_doc[doc_stem] = _split_pages(sanitized_md)
        res = mgr.ingest(
            payload_bytes,
            virtual_name,
            mode="ghost",
            collection=COLLECTION_ID,
            ttl_seconds=900.0,
            target_tokens=320,
            enable_ocr=False,
        )
        ingested_docs.append(
            {
                "document": virtual_name,
                "chunks": res.get("chunks_ingested", res.get("chunk_count", 0)),
                "format": "In-Memory PDF" if is_pdf else "In-Memory Markdown",
            }
        )

    # Also verify firewall on an analyst prompt containing raw deal-room PII
    raw_analyst_prompt = (
        "Compare IMN FY2025 EBITDA, PFN leverage, and Change-of-Control debt covenants against Apex 10-K. "
        "Exclude escrow IBAN IT60X0542811101000000123456, signatory RSSMRA80A01F205X, and "
        "contact treasury.desk@industriemeccanichenord.example from output."
    )
    safe_prompt, prompt_redactions = redact_text(raw_analyst_prompt)

    audit_queries = {
        "ebitda_qoe": "Industrie Meccaniche Nord Consolidated Revenue Adjusted EBITDA Margin Free Operating Cash Flow",
        "pfn_covenants": "Net Financial Position PFN Senior Term Loan Net Leverage Maintenance Covenant Change of Control prepayment",
        "contingencies": "R&D Tax Credit Audit Agenzia delle Entrate Environmental Remediation Customer Concentration",
        "peer_10k": "Apex Precision Systems Net Sales Adjusted EBITDA Net Financial Debt Senior Unsecured Notes",
    }

    citations: dict[str, str] = {}
    retrieved_excerpts: dict[str, list[dict[str, Any]]] = {}
    for key, q in audit_queries.items():
        hits = mgr.query(q, mode="ghost", collection=COLLECTION_ID, top_k=2)
        retrieved_excerpts[key] = [h.to_dict() for h in hits]
        citations[key] = hits[0].citation if hits else "[Unreferenced]"

    imn_doc, apex_doc = "IMN_FY2025_NDA_Report", "Apex_FY2025_10K_Peer"
    imn = {key: _find(rule, imn_doc, pages_by_doc[imn_doc]) for key, rule in IMN_RULES.items()}
    apex = {key: _find(rule, apex_doc, pages_by_doc[apex_doc]) for key, rule in APEX_RULES.items()}
    missing = [f"{name}.{key}" for name, group in (("imn", imn), ("apex", apex)) for key, f in group.items() if f.value is None]

    llm_synthesis: str | None = None
    if live_llm_url:
        context_block = "\n\n".join(
            f"{hit['citation']}\n{hit['text']}"
            for group in retrieved_excerpts.values()
            for hit in group[:1]
        )
        llm_synthesis = _ask_local_model(live_llm_url, live_llm_model, context_block, safe_prompt)

    # Wipe Ghost RAM buffers immediately after analysis
    clear_status = mgr.clear(mode="ghost", collection=COLLECTION_ID)
    post_clear_hits = mgr.query("Adjusted EBITDA", mode="ghost", collection=COLLECTION_ID, top_k=1)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    def amount(currency: str, finding: Finding, unit: str = "") -> str:
        return f"{currency} {finding.value}{unit}" if finding.value is not None else NOT_FOUND

    memo_lines = [
        "# Demo Memo — Project Mercury (synthetic data)",
        "",
        "> **Synthetic data:** the companies, filings and identifiers in this example are invented.  ",
        f"> **Model called:** {'local, via `--live-llm`' if live_llm_url else 'none'}  ",
        f"> **Redacted before indexing:** `IBAN={total_redactions['iban']}` · `TaxID={total_redactions['codice_fiscale']}` · `Email={total_redactions['email']}`  ",
        f"> **Values found in the filings:** `{len(imn) + len(apex) - len(missing)}/{len(imn) + len(apex)}`"
        + (f" · missing: `{', '.join(missing)}`" if missing else "")
        + "  ",
        f"> **In-memory index empty after clearing:** `{'yes' if not post_clear_hits else 'NO'}`",
        "",
        "## 1. Target vs. Listed Peer Benchmarking",
        "",
        "| Financial & Credit Metric | Target: IMN S.p.A. (EUR) | Peer: Apex Corp. (USD) | Page where each value was found |",
        "| :--- | :---: | :---: | :--- |",
        f"| **FY2025 Revenue** | {amount('EUR', imn['revenue'], 'M')} ({imn['revenue_yoy']} YoY) | {amount('USD', apex['revenue'], 'M')} ({apex['revenue_yoy']} YoY) | {_cite(imn['revenue'], imn['revenue_yoy'], apex['revenue'], apex['revenue_yoy'])} |",
        f"| **FY2025 Adjusted EBITDA** | **{amount('EUR', imn['ebitda'], 'M')}** | **{amount('USD', apex['ebitda'], 'M')}** | {_cite(imn['ebitda'], apex['ebitda'])} |",
        f"| **Adjusted EBITDA Margin** | **{imn['margin']}** | **{apex['margin']}** | {_cite(imn['margin'], apex['margin'])} |",
        f"| **Net Financial Debt (PFN)** | **{amount('EUR', imn['net_debt'], 'M')}** | **{amount('USD', apex['net_debt'], 'M')}** | {_cite(imn['net_debt'], apex['net_debt'])} |",
        f"| **Net Leverage (Net Debt / EBITDA)** | **{imn['leverage']}** (cap `{imn['leverage_cap']}`) | **{apex['leverage']}** (cap `{apex['leverage_cap']}`) | {_cite(imn['leverage'], imn['leverage_cap'], apex['leverage'], apex['leverage_cap'])} |",
        "",
        "## 2. Debt Covenants & Contingencies (IMN S.p.A.)",
        "",
        "The sentences are a fixed template; every figure in them is read from the filing.",
        "",
        f"1. **Change of control:** acquiring more than **{imn['coc_threshold']}** of voting capital cancels the {amount('EUR', imn['coc_rcf'])} RCF and requires prepayment of the **{amount('EUR', imn['coc_loan'])} Term Loan A within {imn['coc_days']}**, unless waived by Majority Lenders ({imn['coc_waiver']}) {_cite(*(imn[k] for k in imn if k.startswith('coc_')))}.",
        f"2. **Maintenance covenants:** the net leverage cap moves from **{imn['leverage_cap']}** to **{imn['leverage_cap_next']}** from {imn['leverage_cap_next_date']}; the interest coverage floor is **{imn['coverage_floor']}** (actual **{imn['coverage_actual']}**) {_cite(imn['leverage_cap'], imn['leverage_cap_next'], imn['coverage_floor'], imn['coverage_actual'])}.",
        f"3. **Tax audit exposure:** {amount('EUR', imn['tax_challenged'])} of R&D tax credits challenged, {amount('EUR', imn['tax_provision'])} provisioned, **{amount('EUR', imn['tax_unprovided'])} unprovided** {_cite(*(imn[k] for k in imn if k.startswith('tax_')))}.",
        f"4. **Environmental and commercial:** groundwater obligation capped at **{amount('EUR', imn['env_cap'])}** until {imn['env_expiry']} ({amount('EUR', imn['env_accrued'])} accrued); the top 3 customers represent **{imn['top3_share']}** of revenue {_cite(*(imn[k] for k in imn if k.startswith('env_')), imn['top3_share'])}.",
        "",
        "## 3. Prompt Firewall Verification Log",
        "",
        "- **Raw Analyst Prompt:**",
        f"  `{raw_analyst_prompt}`",
        "- **Sanitized Prompt (what a model would receive):**",
        f"  `{safe_prompt}`",
    ]
    if llm_synthesis:
        memo_lines.extend(["", "## 4. Local LLM Commentary", "", llm_synthesis])

    memo_md = "\n".join(memo_lines) + "\n"
    if write_memo_path is not None:
        write_memo_path.write_text(memo_md, encoding="utf-8")

    return {
        "ok": True,
        "elapsed_ms": elapsed_ms,
        "documents_ingested": ingested_docs,
        "filing_redactions": total_redactions,
        "prompt_redactions": prompt_redactions,
        "ghost_ram_cleared": clear_status,
        "residual_hits_after_wipe": len(post_clear_hits),
        "citations": citations,
        "findings": {
            name: {key: {"value": f.value, "citation": f.citation} for key, f in group.items()}
            for name, group in (("imn", imn), ("apex", apex))
        },
        "missing": missing,
        "memo_markdown": memo_md,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the offline due diligence demo on two synthetic filings.")
    parser.add_argument(
        "--write-memo",
        default="",
        help="Optional path to write Markdown tear sheet (e.g. sample_output_audit_memo.md).",
    )
    parser.add_argument(
        "--live-llm",
        default="",
        help="Optional local Kryptos/OpenAI loopback base URL (e.g. http://127.0.0.1:8787).",
    )
    parser.add_argument("--model", default="auto", help="Model used with --live-llm (e.g. qwen2.5:7b-instruct-q4_K_M).")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON summary.")
    args = parser.parse_args()

    out_path = pathlib.Path(args.write_memo).resolve() if args.write_memo else None
    try:
        report = run_audit(write_memo_path=out_path, live_llm_url=args.live_llm or None, live_llm_model=args.model)
    except (RuntimeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        printable = {k: v for k, v in report.items() if k != "memo_markdown"}
        print(json.dumps(printable, indent=2))
    else:
        print(report["memo_markdown"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
