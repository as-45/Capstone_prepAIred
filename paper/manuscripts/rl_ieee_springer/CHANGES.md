# CHANGES.md — RL reorientation: IEEE + Springer drafts

Scope: `paper/manuscripts/rl_ieee_springer/{ieee,springer}/main.tex`. Both compile cleanly (verified with
MiKTeX `pdflatex`, two passes each, no undefined references/citations, no overfull boxes left). No file outside
`paper/manuscripts/rl_ieee_springer/` was created or modified; nothing in `agents/`, `rl/`, `services/`,
`apps/`, or any frozen research artifact was touched.

- `ieee/main.tex` — `documentclass[conference]{IEEEtran}`, two-column, 6 pages (incl. references).
- `springer/main.tex` — `documentclass[runningheads]{llncs}` (matching `ADCOM2027_Track2_Final/main.tex`'s
  class, per your choice), single-column, 12 pages.
- Both are double-blind anonymized ("Anonymous Author(s)" / "Anonymous Institution"), per your choice.
- Both reuse the existing figures at `paper/manuscripts/figures/fig_p3_{equivalence,guardrail,divergence_volatility}.pdf`
  unchanged, and reproduce every locked number from `paper/manuscripts/paper3/claim_ledger_v2.md` verbatim.

## What changed relative to the source (`paper/manuscripts/paper3/manuscript.md`), and why

All of Paper 3's claims, numbers and figures carry over unchanged in meaning; nothing numeric was invented,
re-derived or softened/strengthened. Changes are restructuring and new framing only:

1. **New title and framing.** "A Controlled Equivalence Study..." → "Guardrailed Reinforcement Learning for
   Adaptive Technical-Interview Difficulty: Architecture, Evaluator Validation, and a Controlled Equivalence
   Study" — surfaces the architecture and evaluator-validation angles your brief asked for, while keeping
   "equivalence" (not "benefit") as the headline, per your decision.
2. **New Introduction contributions list** (brief's 4-item template, adapted to the honest framing): MDP
   formulation, architecture description, equivalence methodology, evaluator reliability check — plus domain
   adaptability demoted to an explicit "fifth, minor point."
3. **New Related Work subsections** (a) CAT/IRT and (d) LLM-as-judge, which did not exist in the source
   manuscript (it only covered RL-in-education and constraint layers). Both are marked `[TODO: cite ...]`
   where no already-verified reference from this project's 14 covers the claim — nothing was cited without
   verification.
4. **New System Architecture section + Fig. 1** (TikZ orchestrator-worker diagram) — this diagram does not
   exist anywhere else in the project; it was drawn from the orchestrator's actual call flow, verified against
   `agents/orchestrator/interview_orchestrator.py` directly in this session.
5. **New Problem Formulation section with equations** — the source manuscript describes the MDP in prose only.
   The equations here were derived by reading `rl/env/interview_env.py`'s `step()` method directly, not by
   formalizing the canonical-truth doc's summary. **This surfaced a real discrepancy**: the canonical truth
   doc (`research/CANONICAL_SCIENTIFIC_TRUTH_CURRENT.md` §D.1) describes the reward as 4 weighted terms; the
   code has 6 active terms, including a configured critical-state bonus/penalty (+0.20/−1.00) the doc's prose
   doesn't mention. Both new documents state the 6-term, code-accurate version and say so explicitly. The
   `persona_bias` term was confirmed to be identically zero in the frozen study (all four per-persona bonus
   constants default to 0 and are not overridden by `frozen_config.yaml`).
6. **New explicit distinction (Section III-A / 3.1):** "evaluator score feeds the reward" (your original
   brief's phrasing) is imprecise — the evaluator's score only ever appears in the controller's *state*
   (training and deployment); the training *reward* used a simulated candidate's score, since training never
   runs the real evaluator pipeline. Stated explicitly so the equivalence result isn't misattributed.
7. **New Evaluator Design section** — reframes existing Paper 2 facts (composite formula, ρ=0.3812
   reliability, cross-encoder provenance) as "what validates the controller's state signal," which the source
   manuscript only mentions in passing.
8. **Condensed Results section** — kept all four tables/three figures and every locked number, but trimmed
   some of the source's most granular descriptive prose (e.g., the full per-rule/per-direction override
   breakdown) to fit; the full detail remains in the source manuscript and the figures' captions.
9. **New Domain Adaptability section** — one paragraph, explicitly marked as an untested design property, per
   your brief's own fallback instruction (no second-domain evidence exists anywhere in the repository).
10. **Limitations section** — reused the source's 22-item checklist content near-verbatim, with one added
    sentence explicitly naming the architecture as "orchestrator-centric... not decentralized," which the
    brief asked for and the source manuscript only implied.

## Full TODO list (ordered by importance for acceptance)

1. **Choose actual target venues** for both IEEE and Springer submissions. Neither draft has a real venue;
   page counts (6 / 12) are provisional defaults (brief's own "assume 6 pages" for IEEE; llncs default style
   for Springer), not a real submission's page limit, margins, or author/formatting rules. `paper/README.md`'s
   "venue TBD" status is unchanged by this task.
2. **Fill the 2 `[TODO: cite ...]` gaps in Related Work** (CAT/IRT survey; LLM-as-judge survey/paper) with
   references verified via Zotero or live search before insertion — not done here, since no such reference
   was already in this project's verified set of 14.
3. **Decide whether to name specific prior AI-interview-prep systems** in Related Work (currently a `[TODO]`
   placeholder was left instead of naming any, since none was pre-verified for this draft).
4. **Approve (or decline) the one-sentence correction to `research/CANONICAL_SCIENTIFIC_TRUTH_CURRENT.md`
   §D.1** flagging the 4-term-vs-6-term reward discrepancy found in item 5 above. I have not edited that file;
   it requires your approval and a changelog entry per its own rules.
5. **Decide on real, author-identifying bylines** if/when you move off the double-blind draft (affiliations,
   ORCID, emails — none were available to fill in beyond what Paper 3's own manuscript already records).
6. **If a second-domain (e.g., medical) pilot is ever run**, report it in Section VIII/8 with the same
   evidentiary standard as the Results section — do not replace the current honest "untested" framing with a
   plausibility argument.
7. **Fine polish once a venue is chosen**: page-budget trimming to the real limit, any venue-mandated
   structure (e.g., IEEE Access vs. a specific conference's own section conventions; Springer journal vs.
   `llncs` conference formatting), and a `.bib`/BibTeX file if the venue's tooling expects one instead of the
   hand-typed `\bibitem` list used here (all 14 entries' metadata already verified, per
   `paper/manuscripts/paper3/inventory.md` — porting to BibTeX is mechanical, not a re-verification task).

## Explicitly not done, and why

- No new experiments were run (no cross-domain pilot, no new baseline). Per your decision to build on Paper 3
  as-is, and per CLAUDE.md, no new X-series experiment may start without its own pre-registered protocol.
- No codebase file was changed, per your explicit instruction for this task.
- The frozen/canonical files (`research/CANONICAL_SCIENTIFIC_TRUTH_CURRENT.md`, `paper/manuscripts/paper3/*`)
  were read but not edited; item 4 above is a proposed edit awaiting your approval, not an applied one.
