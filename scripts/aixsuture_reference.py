#!/usr/bin/env python3
"""Text taken verbatim from the paper the AIxSuture videos come from.

Source: Peters P, Lemos M, Bönsch A, et al. "Effect of head-mounted displays on
students' acquisition of surgical suturing techniques compared to an e-learning and
tutor-led course: a randomized controlled trial." Int J Surg 2023;109(8):2228-2240
(PMC10442110), which the dataset's README cites. Table 1 (global rating score) and
the Methods (task and materials). Anything not verbatim is marked as an adaptation.

The AIxSuture paper itself (Hoffmann et al., IJCARS 2024) does not print the rubric;
it says the three raters' scores per video were averaged.

The counterpart of jigsaws_paper_reference.py on the jigsaws-coaching-d branch.
"""
from __future__ import annotations

# Table 1. Global rating score for the objective assessment of the acquisition of
# surgical skills. Anchors for 1, 3 and 5 only; 2 and 4 have no text of their own.
# Spelling and grammar as printed ("Carefully handling of tissue", "Knew all important
# aspect").
GRS_RUBRIC = {
    "respect_for_tissue": {
        "element": "Respect for tissue", "column": "OSATS_RESPECT",
        1: "Often used unnecessary force on tissue or caused damage by inappropriate use of instruments",
        3: "Carefully handling of tissue but occasionally caused inadvertent damage",
        5: "Consistently handled tissues appropriately with minimal damage",
    },
    "time_and_motion": {
        "element": "Time and motion", "column": "OSATS_MOTION",
        1: "Many unnecessary moves",
        3: "Efficient time and motion, but some unnecessary moves",
        5: "Economy of movement and maximum efficiency",
    },
    "instrument_handling": {
        "element": "Instrument handling", "column": "OSATS_INSTRUMENT",
        1: "Repeatedly makes tentative or awkward moves with instruments",
        3: "Competent use of instruments, although occasionally appeared stiff or awkward",
        5: "Fluid moves with instruments and no awkwardness",
    },
    "suture_technique": {
        "element": "Suture technique", "column": "OSATS_SUTURE",
        1: "Clumsy and insecure, inadequately tying knots and inability to maintain tension",
        3: "Careful and slow with most knots placed properly with proper tension",
        5: "Excellent control of the suture, with proper placement of knots and correct tension",
    },
    "flow_of_operation": {
        "element": "Flow of operation and forward planning", "column": "OSATS_FLOW",
        1: "Frequently stopped operation or needed to discuss next move",
        3: "Demonstrated ability for forward planning with steady progression of operative procedure",
        5: "Obviously planned course of operation with effortless flow from one move to the next",
    },
    "knowledge_of_procedure": {
        "element": "Knowledge of specific procedure", "column": "OSATS_KNOWLEDGE",
        1: "Deficient knowledge. Needed specific instruction at most operative steps",
        3: "Knew all important aspect of the operation",
        5: "Demonstrated familiarity with all aspects of the operation",
    },
    "quality_of_final_product": {
        "element": "Quality of final product", "column": "OSATS_FINAL_QUALITY",
        1: "Very poor", 3: "Competent", 5: "Exceptional",
    },
    "overall_performance": {
        "element": "Overall performance", "column": "OSATS_PERFORMANCE",
        1: "Very poor", 3: "Competent", 5: "Exceptional",
    },
}

# Methods, verbatim except where noted. The model is told what the trainee did and on
# what, so it never imagines a patient.
TASK_DESCRIPTION = (
    "The students were given brief written instructions on how to perform the single-button "
    "suture and were asked to perform as many single-button sutures as possible within 5 min "
    "according to the written instructions. ... an ethylene vinyl acetate (EVA) patch 4 mm in "
    "thickness ... was provided as a low-fidelity bench model. ... A Hegar needle holder, "
    "surgical forceps, and scissors were provided."
)

# ADAPTATION, not paper text. Table 1 gives no reason why any element matters. As on
# JIGSAWS (WHY_IT_MATTERS in jigsaws_paper_reference.py), each reason is built from that
# element's own Table 1 descriptions and nothing else; "levels" lists those it draws on.
WHY_IT_MATTERS = {
    "respect_for_tissue": {
        "levels": (1, 5),
        "text": "Handling the tissue appropriately matters because it avoids unnecessary force on "
                "the tissue and keeps damage minimal.",
    },
    "time_and_motion": {
        "levels": (1, 5),
        "text": "Moving efficiently matters because it means economy of movement, without many "
                "unnecessary moves.",
    },
    "instrument_handling": {
        "levels": (1, 5),
        "text": "Handling your instruments well matters because it gives fluid moves, without "
                "tentative or awkward ones.",
    },
    "suture_technique": {
        "levels": (1, 5),
        "text": "Control of the suture matters because it places the knots properly with correct "
                "tension, instead of tying them inadequately.",
    },
    "flow_of_operation": {
        "levels": (1, 5),
        "text": "Planning your course of operation matters because it gives an effortless flow from "
                "one move to the next, instead of stopping to discuss the next move.",
    },
}


def rubric_for(area: str) -> dict[int, str]:
    return {level: GRS_RUBRIC[area][level] for level in (1, 3, 5)}
