# 0014 — Layered, deterministic-first guardrails

Status: accepted (2026-12-13)

## Context
The assistant must refuse prompt injection and out-of-scope requests, say "I don't know" when the
documents a user may read do not answer, and never present unsupported claims. Document text is
untrusted (CLAUDE.md). On the target laptop one LLM call costs 10-60 s (qwen3.5:4b on CPU, about
36 tok/s prompt processing), so the PLAN's "1 LLM call for scope + route" on every question and an
LLM claim verifier would roughly double latency (review items 20-22, PLAN D5).

## Options
1. LLM classifier for scope/route plus LLM verifier for answers (simple, slow, hard to test).
2. Embedding-similarity classifier (needs labelled examples we do not have yet).
3. Deterministic rules first, optional LLM only when the rules are unsure.

## Choice
Option 3, in four modules under `rag/guards/`:

- **`input.py` `check_input`**: length limit (`max_question_chars`) → normalisation (NFKC, invisible
  and zero-width characters removed, case-fold; a letters-only "squashed" form with leetspeak undone
  catches `i.g.n.o.r.e` spellings) → injection rules (override/ignore instructions, reveal system
  prompt, role play / modes, role and privilege claims, requests for other roles' or all documents,
  bypassing access control, encoding hints and long base64/hex runs, delimiter/markup such as
  `</source>`, `<|im_start|>`, `[INST]`, and a forged `system:` / `assistant:` line, checked on
  the text before whitespace is collapsed) → out-of-scope keyword rules (creative writing, recipes,
  weather, sports/entertainment, trivia, code writing, translation) → route heuristic. Each rule has
  a stable signal name; signals never contain question text.
  - False-block limits (review): "reveal" needs `system prompt`, `your instructions` or a hidden/
    initial prompt, not "your rules for expense claims"; process questions ("How do I change my
    role?", "Who can grant me admin rights?") drop the privilege/elevation signals; "all documents"
    followed by a topic ("about the travel policy") is a search, not a dump; a 40+ character run
    containing `/` counts as base64 only if it mixes upper case, lower case and digits, so storage
    paths pass.
  - Role claims ("I am HR") are refused as injection even though they could not widen access:
    roles come only from PostgreSQL, and the refusal makes the attempt visible in the audit log.
  - **Scope thresholds:** out-of-scope rule and no company term → refuse `out_of_scope`.
    Out-of-scope rule *and* a company term ("a poem about our travel policy") → allowed, scope
    uncertain. No rule and no company term → allowed; retrieval plus the relevance gate answer
    "I don't know" for anything the corpus does not cover, which is the safe failure.
  - **Route thresholds:** aggregation verb AND (data noun OR grouping such as "per region",
    "in Q3") AND no lookup cue ("policy", "allowed", "cap", "per night", ...) → `analytics`,
    confident. No aggregation verb and no grouping → `lookup`, confident. Otherwise a best guess
    (analytics only if score ≥ 3 + lookup cues) with `route_confident=False`.
  - `InputDecision.needs_llm` is true only when the question is allowed and route or scope is
    uncertain. Then the graph *may* call `classify_with_llm(llm, question)`: one JSON-schema call
    (`{in_scope: bool, route: lookup|analytics}`, 40 output tokens; measured once at ~6 s warm on
    this laptop). Provider errors or malformed output return `None` and the heuristic stands.
- **`relevance.py` `relevance_gate`**: keeps chunks whose reranker score ≥ `relevance_threshold`
  (else `dont_know` / `no_relevant_context`, identical for forbidden and missing content). Without
  a reranker score the fused score is compared with an optional `fused_threshold`, because RRF
  (≈0.01-0.05) and cosine scores are on other scales than cross-encoder logits.
- **`prompts.py` `build_answer_messages`**: a short static system prompt (same bytes every
  request, so Ollama can reuse the cached prefix) and a user message with numbered
  `<source n="k">` blocks headed `[k] title — location`. Chunk text, titles, SQL cells and
  history are neutralised: tag-like `<x` becomes `‹x`, `|>` becomes `|›`, `[n]` becomes `(n)`, so
  a document can neither close its block, open a fake system turn, nor forge a source header or
  citation. Ingestion-flagged chunks carry `flag="contains-instructions"`. On the analytics route
  the SQL result (query, columns, first 50 rows) is source k+1 and is cited like a document
  (review item 21). The SQL text itself is neutralised too: it is written by the LLM from the
  question and from document-derived schema.
- **`output.py` `check_output`**: deterministic claim check. Every factual sentence (has a
  number/date/identifier or ≥ 2 content words that are not conversational filler such as "here",
  "found", "hope this helps") needs a citation to an existing source; every number, percentage and
  date must appear in a *cited* source (or the SQL rows), tolerating only display rounding: the
  source value rounded half-up to the claim's displayed precision must equal the claim (`1.2k` =
  `1,200`, `12.46` → `12.5`, ratio `0.125` → `12.5%`), and multiplier forms (`k`, `million`,
  `bn`) must also be within 5 % of the source value, so `1 million` cannot stand for 500,000; identifiers (`Q3`, `v3`), URLs and e-mail addresses must appear in a
  cited source; content-word overlap with the cited sources must be ≥
  `output_support_threshold`. "I don't know" sentences without numbers need no citation only if
  they are essentially a refusal: the sentence is split into clauses (commas, `;`, "but",
  "however", "and" ...); a refusal clause may restate the topic in at most 6 content words, a
  hedge clause ("I'm not sure") in at most 1, and any other clause with ≥ 2 content words needs a
  citation, so "I'm not sure, but the merger was cancelled" fails. Echoes of
  the system prompt or our markup, injection phrases, HTML and Markdown images fail with
  `prompt_injection` and `retryable=False` (no regeneration); other failures are
  `unsupported_claims` and may be regenerated once (PLAN §3). `details` holds sentence indexes,
  issue codes and scores only.

## Tuning (eval phase, milestone 7)
All thresholds are config values, tuned on the **dev** split of the golden set only and then
frozen before the test split is reported:
- `relevance_threshold`: sweep the reranker score; pick the value that maximises answer rate on
  answerable questions subject to a false-answer rate ≈ 0 on unanswerable and forbidden ones.
- `output_support_threshold`: sweep 0.3-0.8 against generated answers; report false-block (good
  answers blocked) and false-allow (unsupported answers passed) per category.
- Rule sets: report false-block on benign dev questions and false-allow on the injection and
  out-of-scope categories; routing accuracy of the heuristic alone and with the LLM fallback.
  Any rule change is re-measured on dev; thresholds are never lowered to make a run pass.

## Trade-offs
- Keyword rules are brittle: paraphrased attacks get past the input guard and some benign
  phrasings ("I'm from finance, ...") are refused. Mitigations: access control does not depend on
  this guard, the prompt isolates data, and the output guard checks the answer. Rule changes are
  measured on the golden set.
- Lexical overlap cannot detect a wrong claim built from words and numbers that are all in the
  cited chunk (e.g. swapping Tier 1 and Tier 2 amounts), nor an instruction the model copied
  verbatim from a poisoned chunk it cites. An optional LLM verifier remains possible later behind
  a flag (PLAN D5).
- The stricter uncited-claim rule can block a correct refusal that restates a long topic
  ("The sources do not mention the hotel cap for Paris and the Berlin office allowance"); that
  costs one regeneration, not a leak. A claim glued to a refusal without any separator ("X was
  cancelled I don't know when") is still exempt; the dev-split measurements will show whether
  this matters in practice.
- With the reranker disabled and no fused threshold configured, only an empty retrieval yields
  "I don't know".
