# Demo Memo — Project Mercury (synthetic data)

> **Synthetic data:** the companies, filings and identifiers in this example are invented.  
> **Model called:** none  
> **Redacted before indexing:** `IBAN=1` · `TaxID=1` · `Email=2`  
> **Values found in the filings:** `30/30`  
> **In-memory index empty after clearing:** `yes`

## 1. Target vs. Listed Peer Benchmarking

| Financial & Credit Metric | Target: IMN S.p.A. (EUR) | Peer: Apex Corp. (USD) | Page where each value was found |
| :--- | :---: | :---: | :--- |
| **FY2025 Revenue** | EUR 148.4M (+9.1% YoY) | USD 215.0M (+8.5% YoY) | `[IMN_FY2025_NDA_Report · p.1]` / `[Apex_FY2025_10K_Peer · p.1]` |
| **FY2025 Adjusted EBITDA** | **EUR 28.2M** | **USD 41.9M** | `[IMN_FY2025_NDA_Report · p.1]` / `[Apex_FY2025_10K_Peer · p.1]` |
| **Adjusted EBITDA Margin** | **19.0%** | **19.5%** | `[IMN_FY2025_NDA_Report · p.1]` / `[Apex_FY2025_10K_Peer · p.1]` |
| **Net Financial Debt (PFN)** | **EUR 59.2M** | **USD 64.5M** | `[IMN_FY2025_NDA_Report · p.2]` / `[Apex_FY2025_10K_Peer · p.2]` |
| **Net Leverage (Net Debt / EBITDA)** | **2.10x** (cap `3.25x`) | **1.54x** (cap `3.50x`) | `[IMN_FY2025_NDA_Report · p.2]` / `[Apex_FY2025_10K_Peer · p.2]` |

## 2. Debt Covenants & Contingencies (IMN S.p.A.)

The sentences are a fixed template; every figure in them is read from the filing.

1. **Change of control:** acquiring more than **50.0%** of voting capital cancels the EUR 20.0M RCF and requires prepayment of the **EUR 62.0M Term Loan A within 15 Business Days**, unless waived by Majority Lenders (>= 66.67%) `[IMN_FY2025_NDA_Report · p.2]`.
2. **Maintenance covenants:** the net leverage cap moves from **3.25x** to **2.75x** from 31 December 2026; the interest coverage floor is **4.00x** (actual **7.42x**) `[IMN_FY2025_NDA_Report · p.2]`.
3. **Tax audit exposure:** EUR 1.85M of R&D tax credits challenged, EUR 0.60M provisioned, **EUR 1.25M unprovided** `[IMN_FY2025_NDA_Report · p.3]`.
4. **Environmental and commercial:** groundwater obligation capped at **EUR 2.50M** until December 2027 (EUR 0.40M accrued); the top 3 customers represent **34.2%** of revenue `[IMN_FY2025_NDA_Report · p.3]`.

## 3. Prompt Firewall Verification Log

- **Raw Analyst Prompt:**
  `Compare IMN FY2025 EBITDA, PFN leverage, and Change-of-Control debt covenants against Apex 10-K. Exclude escrow IBAN IT60X0542811101000000123456, signatory RSSMRA80A01F205X, and contact treasury.desk@industriemeccanichenord.example from output.`
- **Sanitized Prompt (what a model would receive):**
  `Compare IMN FY2025 EBITDA, PFN leverage, and Change-of-Control debt covenants against Apex 10-K. Exclude escrow IBAN [REDACTED:IBAN], signatory [REDACTED:CODICE_FISCALE], and contact [REDACTED:EMAIL] from output.`
