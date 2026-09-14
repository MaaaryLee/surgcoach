# QA Design Rules

What has to hold for a generated QA record to be worth having, distilled from the
JIGSAWS locate batches. The question form is specific to a dataset's annotations;
these rules are not. When porting to a new dataset, the questions get redesigned and
this list stays fixed.

Each rule below cost something to learn. Where a rule exists because of a specific
failure, the failure is named -- a rule with no reason attached gets dropped by the
next person.

## 1. What the annotation has to support

**1.1 The annotation must assert something per unit, not per video.** "This trial
contained a needle drop" cannot answer "which attempt went wrong". The unit can be
an occurrence, a segment, a frame range -- but it has to be addressable.

**1.2 Negatives must be derivable.** The annotation has to distinguish *nothing
happened here* from *this was not annotated*. This is the rarest property and the
most valuable: 227 of 295 JIGSAWS records are negatives, and they are the only test
of whether the model invents a fault where there is none. A dataset that lists
errors without scoring the clean instances gives you the faults and nothing to check
invention against.

**1.3 Skip any unit whose annotation is incomplete.** A JIGSAWS gesture is dropped
unless every one of its occurrences in that trial carries a label; otherwise "did
any of them go wrong" has no defensible answer. Partial coverage is worse than none,
because it looks answerable.

**1.4 Verify alignment before generating, and refuse to run if it fails.** Labels
must map exactly onto the segmentation used to enumerate units. The failure to guard
against is not a crash: it is attaching the right finding to the wrong moment, which
produces a batch that looks entirely healthy and is wrong throughout.

## 2. What the question may and may not contain

**2.1 The question withholds the finding.** The annotation goes to the answerer
separately. An early version put the measurement in the question, and 24% of an
answer's content words then already appeared in its own question against 6% for the
older templates -- the answer could only paraphrase and append advice. As training
data such a pair is close to worthless: the finding is recoverable from the question
without seeing the video.

**2.2 No timestamp, no ordinal, no count.** Locating the unit is the task. Handing
over the clock deletes it; handing over the count means the model judges N known
segments rather than finding them.

**2.3 Do not lead the answer** -- unless a reviewer has explicitly sanctioned the
wording, which happened here and is recorded at the call site. "One or more of those"
presupposes a non-empty set and is false for three quarters of the records.

**2.4 Several templates, differing in sentence type rather than by synonym.** A
17-template bank was rejected for reading as synonyms of one another; the surviving
seven differ in where the question sits, how many sentences it takes, and whether it
is a question at all. Note the ceiling: distinct question strings are capped at
(number of labels x number of templates), so repetition across records is structural
rather than a fault, and worth stating in any report before a reader notices it.

**2.5 Every template must be grammatical for every label the dataset uses.** A label
is often a phrase, not a noun -- "pushing the needle through the tissue" -- so only
some frames survive substitution. "The trainee being {label}" expands to "being
pushing the needle through the tissue". Validate each template against every label
before shipping, not against one convenient example.

**2.6 Readable on a first pass.** Two templates were rejected for centre-embedding:
they held a long subject open before the verb and buried the yes/no gate mid-clause.
That is what packing recurrence, a gate and a "which" into one sentence costs.

## 3. What the answer may contain

**3.1 Only what the annotation states. Inference goes in its own field.** Measured
before the split: 31% of the answer text was causal inference nothing recorded, with
nothing marking which 31%. The labels say THAT something happened, never WHY. Both
are worth having; a reader cannot tell them apart once they share a paragraph.

**3.2 The constraint is on claims, not on wording.** "Every clause must trace to a
line you were given" was read as an instruction to quote, and answers lifted eight
words at a stretch from the annotation. Verifiable is not verbatim -- a reviewer can
check a paraphrase against a label perfectly well.

**3.3 Name the unit precisely enough to score.** "Two of those three transfers" is
true and unscoreable. An ordinal, an all-form, or an index can be checked against
stored indices; a bare count cannot.

**3.4 A negative must state the outcome, not just that the action happened.** "The
trainee pulled the suture on all five attempts" is true and answers nothing.

**3.5 Claim nothing the modality cannot support.** For annotation-only records that
means no wrists, grip force, tremor or posture -- and the rule holds in the inference
field too. A hedge does not license a claim about something nobody could see.

**3.6 No advice.** Of the three things an answer can contain -- that it happened,
what caused it, what to do about it -- only the first is recorded. The correction is
an inference on top of an inference, and nothing anywhere records whether it was
right. It was also where almost all the repetition lived.

## 4. Stopping the answers converging

**4.1 Assign a choice per record rather than offering a list.** This is the single
most reusable finding. Offering six hedges and asking for variety produced 62% on
one of them; "most likely" had previously reached 26 of 27 answers. The model answers
one record at a time and cannot see that every other answer reached for the same
item, so a choice it cannot observe the consequences of is not a choice it can vary.
Assign the hedge, and assign the answer's opening, by hash of the record's own seed
-- deterministic, so a rerun stays comparable.

**4.2 Anything written in the facts will appear in the answers.** Nine separate
instances. "The step needed several attempts" produced answers about "the step" that
would read identically for any action; "marked as an error" produced answers
narrating the annotation process; "the four pulls went cleanly" as an example
produced a pushing gesture described as pulling. **Write the facts the way an answer
should read, not the way a data structure should print.** Where a generic noun would
be borrowed, remove the noun rather than adding a prohibition -- subtraction worked
where four successive prohibitions had not.

**4.3 Mixing hash functions matters.** Template, hedge and opening are all chosen
from one seed; if they use the same mixing function and the bank sizes share factors,
the picks move in lockstep and whole combinations never appear.

## 5. Checking

**5.1 Verify against the annotation, not against plausibility.** A check that asks
"does this sound right" is not a check.

**5.2 Key patterns on shape, not on the phrasings you have seen.** Every pattern
built by enumeration has had to be rewritten: NO_FAULT six times, ALL_WORD,
FINDING_TERMS, UNEARNED_PRAISE, the anchoring word list. A pattern built from the
examples in front of you catches last batch's failure, never this one's.

**5.3 A check that fires on correct answers is worse than none.** It makes a clean
batch look dirty and teaches the reader to skim. One polarity check produced six
false positives and no true ones and was deleted rather than tuned.

**5.4 Wrong in both directions at once means it is not a regex judgement.** One
scope check simultaneously missed "while the first three finished cleanly" and fired
on "proceeded with a misoriented grip during the first and second attempts", which
was the fault being reported. Replaced with a structural version -- compare the units
the answer names against the units the annotation marks -- which is exact where the
lexical version could not be.

**5.5 Prefer a structural check to a lexical one wherever the grounding knows the
answer.** The question is rarely "does this sentence sound positive" and usually
"does it talk about a unit the annotation did not mark".

**5.6 Loosening a check requires re-running every earlier batch.** Every relaxation
here was verified not to hide a known defect. A threshold chosen from a measured
distribution beats one chosen by taste: the answer/question overlap limit moved to
70% because the median was 17%, the 90th percentile 38%, and the only exceedances
were correct terse answers.

## 6. Evaluating with a model

**6.1 The judge must not be the model that generated the answers**, for any check it
could be blind to on its own output. Originally this was about plausibility scoring.
It survives that domain's removal: `cause_check` asks whether an inferred cause
claims something unobservable, and the model that wrote the cause wrote it believing
it was fine.

**6.2 Prove the judge can fail before trusting that it passed.** Feed it records
that each break exactly one domain. A judge scoring those full marks would score the
whole batch full marks, and that output is indistinguishable from a clean result.

**6.3 Report domains separately, never summed.** A single figure hides which check
failed, and the checks are not interchangeable: a localization deduction is the wrong
occurrence named, a scope deduction is a sentence to delete. Report the abstention
count beside them. Never average a categorical check against a 0-2 score -- there is
no order between "claims something unobservable" and "gives advice", so a mean would
invent one.

**6.4 A rubric written for an earlier design will punish the current one.** v1.1's
evidence domain required a timestamp, which this design deliberately removed on the
reviewer's own reasoning -- applied unchanged it would have scored a correct batch
near zero on a third of its weight.

**6.5 Do not ask a model to score what nothing can verify.** v3's `rationale_score`
rated whether an inferred cause was "plausible and specific", 0-2. Over 295 records
it used two of its three levels, covered 23% of the batch, and **24 of its 25
deductions gave one reason** -- "plausible but generic". One bit, at a GPU-hour, and
the bit described our own generator: causes get an opening assigned by hash, so ten
of 68 begin "This is what happens when". The number read like a data-quality metric
and was not one.

Split such a question by what can answer it. **Genericity is computable**, so
`cause_genericity.py` computes it -- a cause is generic if it contains no content
word from its own error type or action label, which is decidable and identical on a
rerun. **Rule violations are decidable**, so `cause_check` asks a model three rules
with named answers. **Plausibility is neither**, so it goes to a surgeon and no
number stands in for one. A score with nothing behind it is worse than a blank,
because a blank does not get quoted.

**6.6 A metric that only ever returns two values is a boolean wearing a scale.**
Check the distribution before defending the design. If one value never appears and
the deductions share a reason, the extra levels are decoration and the reason is the
finding.

## 7. What none of this establishes

Everything above concerns whether a record is faithful to its annotation. It says
nothing about two things that matter, and both should be stated wherever numbers
from this pipeline are quoted.

**The inferred causes are unvalidated.** No annotation confirms or denies them, and
a model judge can only filter the obviously wrong. They need someone who operates.

**"Correct" means the pipeline turns annotations into truthful text.** The model
never saw a frame. It does not demonstrate that a model could find these findings in
video, which is a different and much harder claim -- and "68/68 correct" reads far
stronger than what it establishes.
