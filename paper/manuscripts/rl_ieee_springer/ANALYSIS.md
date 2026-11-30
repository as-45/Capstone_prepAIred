# ANALYSIS.md — Phase 0: RL-reorientation paper, IEEE + Springer

Scope note: this is a documentation/paper-workspace file only. No code under `agents/`, `rl/`, `services/`,
`apps/` was modified to produce it, and none will be modified in Phase 1/2/3 either, per the user's explicit
instruction. All reads were read-only.

User decisions locked in for this task (2026-11-24):
1. Main contribution is reframed **honestly around the registered equivalence result** (PPO ≈ a trivial
   state-blind "always Same" baseline under shared guardrails) — not a claimed RL benefit.
2. The new IEEE and Springer drafts are **built on** `paper/manuscripts/paper3/manuscript.md` and its stored
   evidence, not an independent new study.
3. Work lives at `paper/manuscripts/rl_ieee_springer/` (this file's directory).

---

## 1. What already exists (do not redo)

`paper/manuscripts/paper3/manuscript.md` is a **complete, audited, IEEE-numbered-section manuscript**
("A Controlled Equivalence Study of Learned and Constant Difficulty Policies in Simulated Technical
Interviews"), already written in exactly the honest frame decision (1) above — it was not produced for this
task, it already exists from an earlier audit pass (2026-09-21). It is prose-complete through Abstract,
I. Introduction, II. Related Work, III. Simulator/Policies/Guardrails, IV. Study Design, V. Results (A–G),
VI. Discussion, VII. Threats to Validity and Limitations, VIII. Reproducibility, IX. Conclusion, and 14
verified references. Supporting files in `paper/manuscripts/paper3/`: `claim_ledger_v2.md` (locked "safe
wording" per claim, with risk level and source artifact for every number), `limitations_checklist.md` (22
items, each mapped to where it appears), `inventory.md` (abstract word count, keyword list, 4 tables, 4
figures, 14 references with verification level). Figures already rendered as both `.pdf` and `.png` in
`paper/manuscripts/figures/`: `fig_p3_equivalence`, `fig_p3_guardrail`, `fig_p3_divergence_volatility`
(there is no `fig_p1_...`/`fig_p2_...` need here — those belong to the other papers).

**Implication:** Phase 1/2 of this task is primarily a *formatting and restructuring* job — porting this
already-verified content into two new LaTeX documents (IEEEtran, Springer) in the brief's target section
order — not a content-authoring job. New content is needed only for: (a) formal MDP equations (not present
in the Markdown manuscript as equations), (b) an orchestrator/agent architecture diagram (not among the 4
existing figures, which are all result plots), (c) the brief's explicit numbered contributions list, and
(d) reference entries in `\bibitem`/BibTeX form (no `.bib` file exists yet — the 14 references exist only as
formatted inline text in `manuscript.md` and as a verification table in `inventory.md`).

## 2. Code-verified technical facts (cross-checked against the actual RL code, not just the canonical-truth
summary — one real discrepancy found, see 2.3)

### 2.1 Algorithm, state, action
- `rl/env/interview_env.py` + `research/experiments/paper3/frozen_config.yaml` (frozen, hash-pinned): **PPO**
  (Stable-Baselines3, `MlpPolicy`, net `[64, 64]`, `lr=3e-4`, `gamma=0.99`, `gae_lambda=0.95`,
  `clip_range=0.20`, `n_steps=2048`, `batch_size=64`, `n_epochs=10`), 24,576 timesteps/seed, 5 training seeds
  (42/123/456/789/999), 5 evaluation seeds (1001/2002/3003/4004/5005).
- **State** `s_t ∈ [0,1]^6`: `(perf, avg_perf, conf, hes, progress=t/T, difficulty/5)` — confirmed in both the
  frozen config and `interview_env.py:565-568` (`obs = [perf, avg_perf, conf, hes, progress, self.difficulty]`).
- **Action** `a_t ∈ {Easier, Same, Harder}` (Discrete(3)), confirmed `interview_env.py:557-561`.

### 2.2 How the evaluator's score enters the loop — this needs precise wording in the paper
Two *different* things both get called "perf", and the brief's phrasing ("how the evaluator's score feeds
into the reward") conflates them:
- **At training time** (the only time a reward is ever computed): `perf` in the reward/state comes from
  `self.sim_candidate.answer_question(...)` — a **simulated candidate's synthetic performance score**
  (`interview_env.py:483-486`). Training is 100% simulation; no real evaluator output is ever involved in
  computing a reward, because training never runs the real evaluator/orchestrator pipeline.
- **At deployment/inference**, the frozen PPO checkpoint only does `policy.predict(obs)` — there is no reward
  at all. The `perf` dimension of that `obs` is the real evaluator's validated score, assembled by
  `agents/orchestrator/interview_orchestrator.py`'s `_adapt_difficulty` → `agents/strategy/hybrid_orchestrator.py`
  from `self._state["last_validated_score"]` (the evaluator's `0.15·S1+0.35·S2_eff+0.50·R` composite, after
  `ScoreValidator`).
- **Correct paper framing:** the evaluator's score is the real-world analogue of the *state* input the
  simulated-training reward was built around; it was never literally present during training. This must be
  stated explicitly (Problem Formulation + Limitations), not glossed as "the evaluator feeds the reward."

### 2.3 Reward formula — real discrepancy vs. the canonical-truth doc's summary
`research/CANONICAL_SCIENTIFIC_TRUTH_CURRENT.md` §D.1 describes the reward as 4 weighted terms (decision
alignment 0.60, outcome delta 0.30, shaping 0.10, stability penalty −0.10). Reading `interview_env.py:542-554`
directly (hybrid mode, the one used for the frozen study) shows **6 active terms**, and `frozen_config.yaml`
confirms two of them are configured with nonzero weights the canonical doc's prose doesn't mention:
```
reward = 0.60·decision_component + 0.30·outcome_component + 0.10·shaping_component
         + stability_penalty              # additive, not weight×metric — see below
         + critical_consistency           # +0.20 if critical-state action matches oracle, −1.00 if not
         + persona_bias                   # value not yet confirmed — see Gap list, item G1
```
where `decision_component = +1`/`−1` (action matches/doesn't match a hand-coded oracle rule),
`outcome_component = tanh(gain · clip(tanh(k·Δperf), ±clip))` (a doubly-saturated score-delta term, not a
plain delta), `shaping_component` is a weighted combination of confidence/hesitation/response-time, and
`stability_penalty = repeat_easier_penalty + oscillation_penalty` is **already a raw additive sum of two
penalty constants**, not `stability_weight × some_metric` as the canonical doc's "−0.10" might suggest. Per
the brief's own rule ("if the paper and the code disagree, the code wins — flag it"), the new paper's
Problem Formulation section must use this 6-term code-accurate form, and **Phase 1 should add one sentence
to `research/CANONICAL_SCIENTIFIC_TRUTH_CURRENT.md` flagging this simplification** (edit requires a
changelog entry + your approval per that file's own rules — I have not touched it).

### 2.4 Guardrails
`G0` (infra failure → hold), `G4` (perf<0.30 & hes>0.60 → Easier), `G1` (perf<0.30 & 0.4≤diff≤0.7 → Easier),
`G2` (conf<0.30 & hes>0.70 & perf<0.80 → Same), `G5` (0.40<perf<0.65 & avg_perf<0.60 → Same), `G6` (perf≥0.90
& gap>0.25 & ¬nervous_expert → Harder) — matches both the frozen config and Paper 3's own §III description
exactly; no discrepancy found here.

### 2.5 Orchestrator call flow (for the new architecture figure)
`handle_voice_answer`/`handle_code_submission` → evaluator (`services/evaluator/app.py`) or sandbox
(`agents/coding_executor/`) → `ScoreValidator` → `_update_session_state` → `_adapt_difficulty` →
`HybridOrchestrator.suggest` (PPO inference, or a non-RL heuristic-recovery fallback if the model isn't
loaded) → `_apply_guardrails` (G4→G1→G2→G3/G5→G6 priority order) → `QuestionTypePolicy.decide_question_type`
(code-vs-verbal; independent of difficulty) → next question served. This is accurate as of the current
working tree (I verified it directly while implementing an unrelated feature earlier in this session) and
matches what Paper 3 §III/Fig. captions already assume informally; no existing figure actually draws it,
though — that's a new diagram, not a re-draw.

## 3. Evidence inventory — what's real, and what every section can honestly claim

| Paper | Real evidence that exists | Status |
|---|---|---|
| RL / difficulty (this paper) | X3-A frozen equivalence study: persona-level MAE difference −0.0350, 95% CI [−0.0818, +0.0021] vs ±0.12 margin → **equivalent, not superior**; heuristic (0.473 MAE) beats every PPO variant; guardrails, not the learned policy, explain the gain over Fixed; PPO is state-dependent (zeroing/shuffling the observation hurts tracking) but more volatile and diverges from Constant-Same in 50/125 action sequences. All numbers above are `FROZEN-VERIFIED`. | Simulation-only. No real-learner claim possible. |
| Evaluator (reward-signal validation) | ρ=0.3812 vs. human consensus (3 raters, 64 constructed answers/8 questions, 95% CI [0.158, 0.577]); full composite scores *below* R-only (0.483) and S1+R (0.488) — "safety-hardened", not accuracy-optimal. | Exploratory/initial; a confirmatory benchmark is planned, not run. |
| Systems/architecture | Concurrency (0 lock errors/isolation violations at 1/5/10/25 threads), SQLite/evaluator latency figures, 9 sandbox-attack programs (4 discriminating). | Real but scoped; some older "fault-tolerant"/"100% acoustic insulation" claims are explicitly withdrawn. |
| Domain adaptability | No second-domain (e.g. medical) run exists anywhere in the repo — question-bank swappability is a code-level design property (the bank is loaded by topic/id, not hard-coded), not a demonstrated case study. | Discussion/Future Work only, per the brief's own fallback rule. |

No new experiments are planned for this task (per your decision to build on Paper 3 as-is). If you want a
cross-domain demonstration or a new baseline run later, that would need its own pre-registered protocol per
CLAUDE.md (`PREREGISTRATION_SPEC.md`) and is out of scope here.

## 4. Proposed structure for both new documents

Same content and claims in both; only class/style/bibliography format differ.

1. **Abstract** — lead with: this is a controlled ablation of whether a learned difficulty policy earns its
   complexity over guardrails+heuristics; headline = equivalence (−0.0350, CI inside ±0.12); one sentence each
   on architecture and evaluator validation; explicit "no benefit claim" sentence (matches existing abstract).
2. **Introduction** — reframe "problem" as *personalization/sequencing under safety constraints*, not
   "we built great RL". Contributions list (brief's 4-item template, adapted): (i) MDP formulation of
   guardrailed difficulty control; (ii) hierarchical orchestrator–worker architecture description; (iii)
   pre-registered equivalence methodology isolating the learned component's contribution from the guardrail
   layer's; (iv) evaluator-reliability validation of the state/reward signal source, reported honestly
   (ρ=0.38, exploratory). Domain-adaptability as a 5th, explicitly minor, forward-looking item only if you
   want it listed at all (currently it's Discussion-only in the source manuscript).
3. **Related Work** — Paper 3 §II already covers (b) RL-for-education and (c) AI-interview-prep implicitly;
   needs an explicit (a) IRT/CAT subsection (not currently present — new, literature-only, no new experiment)
   and (d) LLM-multi-agent/LLM-as-judge subsection (new; the evaluator's CrossEncoder/LLM-as-judge framing
   connects here, citing only what's already verified/in Zotero — none invented).
4. **Problem Formulation** — new equations section using the §2.1–2.3 facts above (6-term reward, 6D state,
   3 actions), explicitly noting training-reward vs. deployment-state distinction (§2.2).
5. **System Architecture** — new TikZ diagram (orchestrator–worker, §2.5) + prose from Paper 3 §III content
   describing policies/guardrails, reframed as "architecture", not "results".
6. **Evaluator Design** — Paper 2 formula + ρ=0.3812 reliability, framed as reward/state-signal validation
   (new framing of existing, already-verified facts; no new numbers).
7. **Experimental Setup** — Paper 3 §III–IV almost verbatim (simulated personas, baselines: Fixed/Heuristic/
   Constant-Same/PPO raw/PPO+guardrails, metrics: tracking MAE, volatility, divergence counts).
8. **Results & Discussion** — Paper 3 §V–VI tables/figures reused as-is (Tables I–IV, Figs. 1–3), same
   numbers, same locked wording from `claim_ledger_v2.md`.
9. **Domain Adaptability** — one short Discussion/Future-Work paragraph only (no case study exists); states
   the question-bank-swap design property honestly as untested.
10. **Limitations & Future Work** — Paper 3 §VII near-verbatim (22-item checklist already exists); explicitly
    add the orchestrator-centric/non-decentralized framing the brief asks for (already implicit in "hub-and-
    spoke orchestrator" language from the canonical-truth doc).
11. **Conclusion** — Paper 3 §IX, reframed one sentence to match the new Introduction's contributions list.

## 5. Gap list — things that must be resolved or explicitly marked `[TODO]`, ordered by importance

- **G1 (blocking the equations).** Confirm `_persona_bias_correction()`'s actual value/range in
  `rl/env/interview_env.py` before the reward equation is finalized — not yet read.
- **G2.** No chosen IEEE venue → template/page-limit are provisional. Per your own brief, I'll use a standard
  two-column IEEEtran conference template and assume 6 pages+refs, marked `\textcolor{red}{[TODO: confirm
  venue/page limit once chosen]}` — matches `paper/README.md`'s existing "venue TBD" stance.
- **G3.** No chosen Springer venue either. I'll default to the **same `llncs` class** the existing
  `ADCOM2027_Track2_Final/main.tex` already uses in this repo, for consistency, unless you want a different
  Springer class (e.g. a journal `svjour3` format) — flagged `[TODO: confirm Springer venue/class]`.
- **G4.** No `.bib` file exists for these 14 references. I'll hand-type `\bibitem`s reproducing the exact,
  already-verified metadata from `inventory.md`/`manuscript.md` (not re-verify from scratch, not invent).
- **G5.** Author list: Paper 3's manuscript carries real, named authors (Dr. Uma D, Naveen S Khadd, Sparsh
  Kumar, Athreya Shashidhara, Manasa S A — PES University CSE). Carry over verbatim unless you want an
  anonymized/double-blind version like the sibling papers' `*_BLINDED.md` variants.
- **G6.** The canonical-truth §D.1 simplification (§2.3) should get a one-line correction with your approval —
  I haven't touched that frozen-adjacent file.
- **G7.** New architecture diagram (§2.5) and new equations (§2.1–2.3) are the only genuinely new *content*;
  everything else is restructuring/reuse of already-locked prose and numbers.

## 6. What I need from you before Phase 1 starts
1. OK to proceed with the structure in §4?
2. Resolve G2/G3/G5 above (venue assumptions, author-identifying vs. blinded).
3. OK for me to read `_persona_bias_correction()` now (read-only) to close G1, before drafting the equations?
