# Measuring models

How Kryptos Core measures the models installed on your computer, and how to read the figures. In the interface: **Models**, then *Which works best here*.

---

## 1. One model (`POST /api/benchmark/run`)

Every benchmark run records:

- **Cold Start vs. Warm Residency:** Whether model weights were loaded from NVMe/SSD into VRAM/RAM during the request.
- **TTFT (`ttft_ms`):** Time to first generated token (including loading, when the model was not in memory, and prompt prefill).
- **Writing speed (`tok_per_sec`):** Tokens after the first one, divided by the time from the first to the last (`decode_s`). Loading and prefill do not lower it. If the whole answer arrives in one piece, the total time is used.
- **Separated Token Accounting:**
  - `thinking_tokens` (chain-of-thought inside `<think>` / `reasoning_content`) and `visible_tokens` (final user-visible output). The split is an estimate.
  - `thinking_tok_s` & `visible_tok_s` repeat the writing speed for the parts that are present: a model writes both at the same pace.
  - `total_tokens`, as counted by the engine when it says so.
- **Hardware:** GPU tier, total/free VRAM, and total/free system RAM.

---

## 2. Comparing installed models (`POST /api/benchmark/compare`)

Compares from 1 to 6 models already installed in Ollama, on your computer, one at a time. Nothing is downloaded and nothing is written to disk.

```json
{"models": ["qwen3:4b-instruct-2507-q4_K_M", "qwen3:14b"], "tests": ["speed", "json", "citation"], "languages": ["it", "en"],
 "questions": [{"question": "In which year was the company in the text founded? ...", "expected": "1998"}]}
```

- **Progress and stop:** the answer is an event stream. Closing it, or `POST /api/benchmark/compare/cancel`, stops the run and unloads the model.
- **Memory:** each model is unloaded before the next one starts. If the free video memory is not enough the model is skipped, with the figures. Models loaded by other programs are left alone, unless the request says `"unload_others": true`.
- **Speed (`speed`):** loading time, time to the first token, reading speed and writing speed are measured separately. After a warm-up round there are three measures: the result is the median, with the lowest and the highest. Loading is measured once, and is faster when the system still has the file in its cache.
- **Quality:** `json` (valid JSON with the requested fields), `citation` (right page of an invented document), `not_found` (says so when the answer is not in the document), `extraction` (amounts and dates), `instructions`. There are two tests per kind and language, and a program checks them: no other model acts as judge. `GET /api/benchmark/compare/tests` lists them.
- **How to read it:** the result is "how many out of how many", without an overall mark. Two or four tests per kind show evident limits; they do not prove that one model is better than another.
- **Your own questions:** up to 20, each with the words expected in the answer. They stay in memory for the length of the run and are not part of the card.
- **Reasoning models:** thinking is switched off, and the result says so.
- **Card to share (`card_markdown`):** graphics card, RAM, versions, models, quantization and results. No computer name, folders, questions or answers. A model name chosen by you appears as it is.

The automatic tests of this feature use a fake engine. They prove the mechanism (order, memory, stop, checks), not the figures: those exist only on a computer with real models.
