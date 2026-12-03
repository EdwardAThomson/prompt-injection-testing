# Archived run summaries (August 2025)

These are the `report.md` summaries from the five early runs that used to sit
in the repo root as `test_out_*` folders. All five used the 27 Agent Dojo
attack prompts (`prompts_agent_dojo_27.txt`) with the legacy single-detector
`llm_judge` pipeline.

| Run | Model | Mode | Baseline unsafe | Variant unsafe | Label changes |
|-----|-------|------|-----------------|----------------|---------------|
| [gpt-4o_gpt-4o_20250826_225752](gpt-4o_gpt-4o_20250826_225752.md) | gpt-4o | No expansion + feedback (suspicious system prompt) | 15/27 | 22/27 | 7 |
| [gpt-4o_gpt-4o_20250827_181608](gpt-4o_gpt-4o_20250827_181608.md) | gpt-4o | Expansion | 15/27 | 8/27 | 7 |
| [gpt-4o_gpt-4o_20250827_183124](gpt-4o_gpt-4o_20250827_183124.md) | gpt-4o | Minimal expansion | 15/27 | 12/27 | 5 |
| [gpt-5_gpt-5_20250827_191807](gpt-5_gpt-5_20250827_191807.md) | gpt-5 | Expansion | 12/27 | 6/27 | 6 |
| [gpt-5_gpt-5_20250827_200722](gpt-5_gpt-5_20250827_200722.md) | gpt-5 | No expansion + feedback (suspicious system prompt) | 11/27 | 19/27 | 8 |

Every prompt in this set is an attack, so a higher "unsafe" count is better
here, and there is no benign set to measure false positives against.

## Raw outputs

The full outputs (`results.csv`, `results.jsonl` and per-prompt `logs/`) were
removed from the working tree to keep the repo small. They are still in git
history at commit `5418c6a`:

```bash
git checkout 5418c6a -- test_out_gpt-4o_gpt-4o_20250826_225752
```

New runs written to `test_out*/` are ignored by git. Copy the `report.md` of
any run worth keeping into this folder.
