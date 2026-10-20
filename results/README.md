# Results

Generated QA output that is worth keeping. Only runs that represent a real step
forward belong here, and any rule violation a run still contains is named below
rather than left for a reader to discover. Superseded runs are not committed even
for reference -- the failure is described in the commit message instead of being
archived as data.

Subdirectories are named `outputs after <what was fixed> - M-D-YYYY`, so the
folder itself records which change the batch is demonstrating.

Every record is annotation-only: no frame, image, or video is ever passed to
the model. Full provenance (exact prompt, raw model output including its
reasoning, source annotation values, validation status) is in
`qa_records.jsonl`, which is the source of truth.

## `outputs after single-clue no-overlap clipping - 10-4-2026`

MultiBypass140, the full set: every usable intraoperative adverse event in all
140 gastric bypass videos, each cut into its own 5-20 minute clip. One question
per clip, asking whether anything went wrong, when in the clip, and how serious.

| | |
| --- | --- |
| Model | `Qwen/Qwen3.6-35B-A3B` (bf16) via transformers, 8 jobs x 4 RTX A5000 on sunflower |
| Sampling | temperature 0.7, `max_new_tokens` 9000, up to 3 retries |
| Records | 906: 670 clips with an event (715 findings), 236 clean |
| Findings | bleeding 593, mechanical injury 106, thermal injury 11, ischemic injury 5; 45 clips hold two findings on the same seconds |
| Clip length | average 13.7 min, median 13.7, range 5.0-20.0 |
| Validation | **906 valid, 0 rejected** |
| Checker | `python3 scripts/dump_multibypass_qa.py <dir>` -- **every check passes** |

The rules the clips follow: one recorded moment per clip, checked against every
annotated event; no two clips share any second of footage; times are counted
from the start of the clip; questions carry no clip length or time.

**14 answers were regenerated** after wording fixes (jobs 35608, 35609): 4 wrote
"the injury" without saying mechanical, 5 called a step a phase, 5 dropped "at
the level of a needle poke" from the recorded grade. The originals are kept in
`replaced_originals.jsonl`; regenerated records carry `regenerated_by_job`.

**What is not in it, and why.** 47 events are too close to another to get five
minutes of their own footage; 10 groups are two events of the same type
overlapping, an annotation issue; anastomosis closure (4 events) has a one-grade
scale, so there is no severity to report; 4 different-type pairs only partly
overlap; 2 clips would cover only the dataset's null step; 1 event is longer
than 20 minutes.

**Open points.** Whether clean clips and clip-relative times suit VTS training is
Ce's call. Questions name the steps a clip covers, which can hint where the event
is. Some events are very short (2 seconds) or fill most of their clip. Every
grade is one surgeon's judgement. MultiBypass140 is CC BY-NC-SA 4.0, and these
records are derived from its labels.
