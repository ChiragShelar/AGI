# Vertical specialists

The conductor's `consult_*` names, input arguments, output envelope, and audit recording remain compatible. `mocks.py` is now an import compatibility shim; implementations live in `verticals.py` and `technical_compliance.py`.

| Specialist | Execution | Boundaries |
| --- | --- | --- |
| Vendor discovery | Local directory lookup, package token matching, quote association | Project directory only, not public-web discovery or independent vendor prequalification |
| Procurement | Local quote parsing, exclusion arithmetic, inbox price revisions, budget ranking | One cached `fast` extraction for unfamiliar quote formats; missing prices are never zero; recommendations are commercial shortlists pending compliance and delivery review |
| Schedule | Local date arithmetic, dependencies, recorded total float | Completion impact is a screening estimate, not a full CPM recalculation; missing lead times and approval dates produce unknown results |
| Communication | One cached `fast` call for drafting or semantic commitment extraction; references detected locally | Drafts only, no sending; exact supporting quotes required; review tentative statements before tracker updates |
| Technical compliance | Existing `reason` route, clause review, local quote verification and verdict calculation | Page evidence, invalid verdict rejection, missing evidence downgraded; reviewed clauses do not certify exhaustive coverage |

Use the existing ignored root `.env` with `GROQ_API_KEY`. Never commit API keys. No key rotation or quota pooling is implemented. Existing SQLite response caching and model fallback apply to all specialist LLM calls. Straightforward spreadsheet searches, vendor lookups, and calculations require no model calls.

Offline checks:

```bash
.venv/bin/python -m unittest tests.test_verticals -v
.venv/bin/python -m tests.test_core
```

Core conflict tests inject a deliberately incorrect claim explicitly, rather than depending on production procurement emitting false delivery assurances.

## Current revision: independent review fixes

All eight original Chirag-review reproductions and three follow-up reproductions were closed in an independent, limited recheck. This is not a claim that all possible defects are eliminated.

- 53 specialist tests pass: 26 in `tests.test_verticals` and 27 in `tests.test_review_regressions`.
- The adjusted core suite passes 29 checks, for 82 current offline checks total.
- No additional live API calls were made for these fixes. The 27/27 saved live checks and 11/14 full-job outcome are historical and precede this revision.
- The unchanged conductor still corrupts specialist facts in its final report. No worker/planner/graph/validator/API/frontend implementation was edited.

Review corrections:

1. Drawing approvals require a positive, vendor-specific statement and date in the job instruction or an exact quote from a referenced mailbox record. Another vendor's approval does not qualify. The manufacturing clock starts at the later of order and approval, and approval evidence accompanies the assessment. Supported wording is deliberately narrow; unsupported evidence remains unknown.
2. Fallback extraction fills missing values instead of overwriting parsed numeric facts; conflicts are recorded. A grounded issuer can replace an unverified generic document heading.
3. Separable same-line exclusions are added individually; ambiguous multi-amount exclusions remain unknown.
4. Exclusion headings and multiline sections are recognized; unpriced or empty sections block complete leveling.
5. Deposit and other lead-time conditions remain intact; missing/unsupported bases no longer default to order.
6. Discovery reports empty extracted PDFs as `OCR_REQUIRED` instead of crashing.
7. Nullable/wrong-type model arrays and quote/status fields are normalized or rejected as controlled input errors. Compliance items also receive shape validation.
8. Report verification now requires one exact `Vendor | Leveled price (USD) | Sources` row per bid, compares Decimal amounts, rejects contradictory/duplicate rows and unstructured vendor-price prose, and resolves citations against actual document pages. It deliberately fails closed; it is not a general narrative fact checker. The conductor has not been modified to emit this format.

Core-test approval scenarios now state the approval explicitly in the fixture job instruction. The full review history is `/tmp/chirag_vertical_review.txt`; fresh offline verification is recorded in ignored `state/review_fix_verification.json`.

Private project records remain unavailable: the user confirmed that only the repo was supplied. Historical data consists of generated Project Alpha documents and a real ABB catalog page with synthetic requirements.

The generic full-job run stalled in repeated conductor searches. The explicit-document job completed all stages after resuming, but its final report changed Northstar's correct USD499,300 to USD486,900 and Meridian's USD500,000 to USD520,300 and lost page citations. This historical failure remains documented, not repaired outside the vertical-only scope. Saved full-job runs used 85,390 tokens, in addition to 39,573 in the saved isolated runs (124,963 total; tiny earlier smoke tests excluded).

Run the current offline coverage:

```bash
.venv/bin/python -m unittest tests.test_verticals tests.test_review_regressions -v
.venv/bin/python -m tests.test_core
```

## Earlier isolated verification

The earlier isolated run passed 23 specialist regression tests, 29 core checks, and 27 live checks. The live checks used real Groq responses with isolated synthetic Project Alpha data, one page of an actual ABB manufacturer PDF, and actual worker tool loops for discovery and procurement-to-schedule handoff. Raw results and token usage are in the ignored `state/vertical_verification.json` (39,573 total tokens across 19 model calls, including failed checks and replays).

The checks caught and fixed:

- A required USD 28,000 option on Meridian's technical page being omitted from its leveled price.
- Decimal prices, unpriced exclusions, and empty PDFs being mishandled.
- Missing submission dates being assumed to be today, and approved submittals being re-reviewed as pending.
- Negated or tentative dates appearing as confirmed commitments.
- Full quote text crowding later vendors out of the conductor's bounded bid artifact.
- A worker dropping the drawing-approval lead-time basis. Schedule now recovers it from recorded procurement results in the same job and flags contradictory supplied lead times.

The real document was ABB BuyLog Section 16, original page 5, downloaded from:
https://library.e.abb.com/public/248acbc0a0724fd29f351be845319f43/16_BuyLog_Switchgear-LV.pdf

Test requirements for that document were synthetic. It is a product catalog, not an actual selected project submittal. That earlier run did not cover private project data, a full planner-generated procurement job, scanned-document OCR, or a production-scale accuracy study. See the current status above for the later full-job results. The worker also supplied an unsupported order date and schedule activity during live testing: schedule calculations identify caller-selected scenario inputs, but a reviewer must still confirm they match the project goal.

Reproduce the opt-in live checks (spends API tokens):

```bash
.venv/bin/python scripts/verify_verticals.py --live --manufacturer-pdf /path/to/16_BuyLog_Switchgear-LV.pdf
```

A prior sandbox can be reused with `--reuse-state /tmp/amber_vertical_verification_...` to reuse its LLM response cache. Credentials are loaded from `.env`; no emails are sent or orders placed.

Full-job test (opt-in, spends tokens):

```bash
.venv/bin/python scripts/verify_procurement_job.py --live --max-tokens 25000
```

`--instruction-file` supplies explicit document paths/job constraints while leaving planning to the real model. `--resume-state` resumes unfinished tasks from a disposable sandbox. `--max-tokens` is a usage stop threshold checked before each API attempt; the final successful request can exceed the threshold. Cached real responses can be reused with `--cache-from /path/to/amber.db`. No test auto-approves actions.
