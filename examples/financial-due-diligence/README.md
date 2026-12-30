# Offline Due Diligence Demo (Synthetic Data)

Confidential financial statements and credit agreements often cannot be sent to a cloud AI service. This small example shows, on two **fictional** filings written for it, what Kryptos Core does before a model is involved.

1. **Redaction first (`prompt_firewall.py`):** fixed rules mask IBANs, Italian tax IDs (`Codice Fiscale`) and email addresses before the text is indexed.
2. **RAM-only index (`mode="ghost"`):** the redacted filings are indexed in memory, without a database on disk, and the index is cleared at the end.
3. **Rule-based extraction with page citations:** regular expressions read each figure from the redacted text and cite the page where it was found. If a figure is missing, the memo prints `NOT FOUND`.

## What it does not do

- It is **not a general financial extractor**: the rules are written for the layout of these two files.
- It does **not call an AI model** by default. The sentences of the memo are a template; only the figures come from the filings.
- The redaction rules cover identifiers with a fixed format. Names, addresses and amounts stay readable.

## Files

- [`filings/01_Industrie_Meccaniche_Nord_FY2025_Report.md`](filings/01_Industrie_Meccaniche_Nord_FY2025_Report.md): invented report of an Italian company, with covenants, a change-of-control clause, contingencies and invented identifiers to redact.
- [`filings/02_Apex_Precision_Systems_FY2025_10K_Excerpt.md`](filings/02_Apex_Precision_Systems_FY2025_10K_Excerpt.md): invented 10-K excerpt of a US peer.
- [`sample_output_audit_memo.md`](sample_output_audit_memo.md): the memo the script produces. A test checks that it matches.

## Run

```bash
# No model and no network needed once the dependencies are installed:
uv run --extra ocr python examples/financial-due-diligence/run_nda_due_diligence.py

# Optional: append commentary from your local model (loopback addresses only).
# First terminal, leave it open:
uv run --extra ocr kryptos-core serve --port 8787
# Second terminal, with a model you have installed in Ollama:
uv run --extra ocr python examples/financial-due-diligence/run_nda_due_diligence.py --live-llm http://127.0.0.1:8787 --model qwen2.5:7b-instruct-q4_K_M
```

Change a figure in `filings/` and run it again: the memo changes with it.
