"""
The PDF report an examiner downloads for one test.

Laid out like the clinic's NIHSS report, as the supervising professor asked:

  1. Patient block, then the total score's range and meaning as a coloured scale (the patient's
     range is shaded), with what the cut-off research says about it.
  2. The results table. Rows that lost points are shaded red; in the scoring criteria, what the
     patient achieved is green and what was missed is red.
  3. Interpretation per cognitive domain (A to F), written from the patient's own results.
  4. Clinical impression, problems found, strengths to maintain, and evidence-based
     recommendations (each with its source).
  5. AI-written summary, graphs, the patient's drawings, general guidance, terminology, references.

Every scored task in the test must be completed for a report. A task that was done and earned 0
is 0; one the patient skipped or didn't finish has no real score, so the report is refused until
the examiner scores it (a correction) or the patient takes the test again. Memory (learning) has
no points and can't be corrected, so it doesn't block the report; the report says its trials
weren't recorded.

    GET /api/sessions/{id}/report.pdf     (the test's examiner only)

Built with ReportLab; the charts are drawn with matplotlib. The AI summary uses webapp/ai.py and
is left out (with a note) when no AI key is set or the service can't be reached. The sources are
listed in webapp/references.py.
"""

import io
import logging
import re
from datetime import date, datetime
from pathlib import Path
from xml.sax.saxutils import escape

import cv2
import matplotlib
import numpy as np

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from fastapi import APIRouter, Depends, HTTPException  # noqa: E402
from fastapi.responses import Response  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.enums import TA_CENTER  # noqa: E402
from reportlab.lib.fonts import addMapping  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.lib.styles import ParagraphStyle  # noqa: E402
from reportlab.lib.units import mm  # noqa: E402
from reportlab.pdfbase import pdfmetrics  # noqa: E402
from reportlab.pdfbase.ttfonts import TTFont  # noqa: E402
from reportlab.platypus import (Image, KeepTogether, PageBreak, Paragraph,  # noqa: E402
                                SimpleDocTemplate, Spacer, Table, TableStyle)
from sqlalchemy.orm import Session  # noqa: E402

from moca_tasks import TASK_IDS, TASK_INFO  # noqa: E402

from . import ai, manual, references, sessions, storage  # noqa: E402
from .auth import current_examiner, get_db  # noqa: E402
from .db import Examiner  # noqa: E402

log = logging.getLogger("moca")
router = APIRouter(prefix="/api")

# --------------------------------------------------------------------------
# The total score's ranges (MoCA developers' severity ranges for the full 30-point test)
# --------------------------------------------------------------------------
NORMAL_CUTOFF = 26
BANDS = [   # (lowest, highest, meaning, colour)
    (0, 9, "Severe cognitive impairment", "#c62828"),
    (10, 17, "Moderate cognitive impairment", "#ef6c00"),
    (18, 25, "Mild cognitive impairment", "#d39e00"),
    (26, 30, "Normal cognitive function", "#2e7d32"),
]


def _band(total):
    return next(b for b in BANDS if b[0] <= total <= b[1])


# --------------------------------------------------------------------------
# The six domains the interpretation is written in (the professor's grouping; 30 points in all)
# --------------------------------------------------------------------------
DOMAINS = [   # (key, letter, name, tasks, colour)
    ("exec", "A", "Executive Functioning and Visuospatial Abilities", (1, 2, 3), "#1b7aaf"),
    ("language", "B", "Naming and Language", (4, 9, 10), "#22a699"),
    ("attention", "C", "Attention and Working Memory", (6, 7, 8), "#f5b841"),
    ("memory", "D", "Memory", (12,), "#5bb8e6"),
    ("abstraction", "E", "Abstract Reasoning", (11,), "#8b7fd1"),
    ("orientation", "F", "Orientation", (13,), "#3f9b6b"),
]
TASK_NAME = {1: "Trail Making", 2: "Cube Copy", 3: "Clock Drawing", 4: "Naming", 5: "Memory (learning)",
             6: "Digit Span", 7: "Letter Attention", 8: "Serial 7s", 9: "Sentence Repetition",
             10: "Verbal Fluency", 11: "Abstraction", 12: "Delayed Recall", 13: "Orientation"}

# what each domain's rehabilitation focuses on, and its plain name in a sentence
DOMAIN_FOCUS = {
    "exec": ("executive functioning, visuospatial processing and organisational skills",
             "executive functioning and visuospatial abilities"),
    "language": ("word finding and verbal expression", "naming and language"),
    "attention": ("sustained attention and concentration", "attention and working memory"),
    "memory": ("learning and recall of new information", "memory"),
    "abstraction": ("reasoning and problem solving", "abstract reasoning"),
    "orientation": ("orientation to time and place", "orientation"),
}

# --------------------------------------------------------------------------
# What each task measures, and what full marks mean (MoCA administration and scoring instructions)
# --------------------------------------------------------------------------
MEASURES = {
    1: "Executive function, set-shifting and visual sequencing.",
    2: "Visuoconstructional ability and visuospatial planning.",
    3: "Visuospatial planning, executive function and the concept of time.",
    4: "Confrontation naming and semantic memory.",
    5: "Registration and encoding of new information.",
    6: "Auditory attention and working memory span.",
    7: "Sustained attention and vigilance.",
    8: "Attention, working memory and mental calculation.",
    9: "Verbal repetition, auditory comprehension and attention to detail.",
    10: "Phonemic verbal fluency and executive retrieval.",
    11: "Abstract reasoning and conceptual thinking.",
    12: "Delayed episodic memory (free recall).",
    13: "Orientation to time and place.",
}
STRENGTH = {
    1: "The patient drew the alternating 1-A-2-B trail without errors.",
    2: "The patient copied the three-dimensional cube accurately.",
    3: "The patient drew the clock contour, all twelve numbers and both hands at ten past eleven.",
    4: "The patient named all three animals.",
    6: "The patient repeated the digits forward and backward correctly.",
    7: "The patient tapped for the letter A with no more than one error.",
    8: "The patient subtracted 7 serially with four or more correct answers.",
    9: "The patient repeated both sentences exactly.",
    10: "The patient produced 11 or more words beginning with F in one minute.",
    11: "The patient described both similarities in abstract terms.",
    12: "The patient recalled all five words without cues.",
    13: "The patient knew the full date, the place and the city.",
}

TERMS = [
    ("Montreal Cognitive Assessment (MoCA)", "A 30-point screening test for mild cognitive impairment; higher scores are better."),
    ("Mild cognitive impairment (MCI)", "Cognitive decline greater than expected for age, with everyday function largely preserved."),
    ("Cut-off score", "The score below which a screening result is treated as possibly abnormal (26 on the original MoCA)."),
    ("Sensitivity / specificity", "The share of people with the condition a test flags, and the share without it that it correctly clears."),
    ("Executive function", "Planning, organising, shifting between tasks and controlling behaviour."),
    ("Cognitive flexibility", "Switching between rules, tasks or ideas, as in the alternating trail."),
    ("Visuospatial ability", "Understanding and reproducing the position and shape of objects."),
    ("Lexical retrieval", "Finding the word for a known object or idea."),
    ("Phonemic fluency", "Producing words that start with a given letter."),
    ("Working memory", "Holding and using information over a few seconds."),
    ("Encoding / retrieval", "Taking new information into memory, and getting it back out later."),
    ("Abstraction", "Recognising conceptual similarities between objects."),
    ("Orientation", "Awareness of the current date, time and place."),
    ("ADL / IADL", "Basic self-care activities (washing, dressing, eating), and wider ones such as managing money, medication, cooking and transport."),
    ("Cognitive rehabilitation", "Goal-directed therapy to improve everyday functioning and independence, rather than test scores."),
    ("Reliable change", "A change in score between two tests that is larger than ordinary test–retest variation."),
    ("Education adjustment", "One point added to the MoCA total for 12 years of formal education or less."),
]
CITED = ["nasreddine2005", "moca_official", "carson2018", "islam2023", "ratcliffe2024",
         "atri2025_instruments", "atri2025_primary", "nice_ng97"]

# --------------------------------------------------------------------------
# Look: grey header cells, thin grid, red rows for lost points (like the NIHSS report)
# --------------------------------------------------------------------------
_fonts = {}


def _font(bold=False):
    """DejaVu Sans (ships with matplotlib) so symbols like ≥ and – print correctly."""
    name = "DejaVu-Bold" if bold else "DejaVu"
    if name not in _fonts:
        folder = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
        pdfmetrics.registerFont(TTFont(name, str(folder / ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"))))
        _fonts[name] = True
    return name


def _styles():
    f, fb = _font(), _font(bold=True)
    for bold, italic in ((0, 0), (1, 0), (0, 1), (1, 1)):     # so <b> and <i> work in paragraphs
        addMapping(f, bold, italic, fb if bold else f)
    grey = colors.HexColor("#666666")
    return {
        "title": ParagraphStyle("title", fontName=f, fontSize=16, leading=21, alignment=TA_CENTER, spaceAfter=14),
        "section": ParagraphStyle("section", fontName=f, fontSize=11.5, leading=15, spaceBefore=12, spaceAfter=6),
        "domain": ParagraphStyle("domain", fontName=fb, fontSize=9.6, leading=13, spaceBefore=9, spaceAfter=2),
        "body": ParagraphStyle("body", fontName=f, fontSize=8.8, leading=12.4, spaceAfter=4),
        "indent": ParagraphStyle("indent", fontName=f, fontSize=8.8, leading=12.4, spaceAfter=4, leftIndent=12),
        "bullet": ParagraphStyle("bullet", fontName=f, fontSize=8.8, leading=12.2, spaceAfter=2, leftIndent=30,
                                 bulletIndent=20),
        "label": ParagraphStyle("label", fontName=f, fontSize=8.8, leading=12.4, spaceBefore=6, spaceAfter=4),
        "note": ParagraphStyle("note", fontName=f, fontSize=7.6, leading=10.2, textColor=grey, spaceAfter=4),
        "cell": ParagraphStyle("cell", fontName=f, fontSize=7.6, leading=9.8),
        "cell_small": ParagraphStyle("cell_small", fontName=f, fontSize=6.6, leading=8.4, textColor=grey),
        "cell_head": ParagraphStyle("cell_head", fontName=f, fontSize=7.8, leading=9.8),
        "scale": ParagraphStyle("scale", fontName=f, fontSize=7.8, leading=10, alignment=TA_CENTER),
        "info": ParagraphStyle("info", fontName=f, fontSize=8.6, leading=11),
        "footer": ParagraphStyle("footer", fontName=f, fontSize=7.8, leading=10, alignment=TA_CENTER,
                                 textColor=grey, spaceBefore=16),
    }


GRID = colors.HexColor("#bdbdbd")
HEAD_BG = colors.HexColor("#efefef")
BAD_ROW = colors.HexColor("#fdecec")
MET, MISSED = "#1e7e34", "#c62828"
PAGE_W = A4[0] - 30 * mm


def _tint(hex_colour, keep=0.16):
    """A pale version of a colour, for shading a cell."""
    c = colors.HexColor(hex_colour)
    return colors.Color(1 - (1 - c.red) * keep, 1 - (1 - c.green) * keep, 1 - (1 - c.blue) * keep)


def _section(title, st):
    return [Paragraph(escape(title.upper()), st["section"])]


def _table(rows, widths, st, head=True, bad_rows=(), extra=()):
    """A grid table. Strings become paragraphs (markup allowed); rows in bad_rows are shaded red."""
    data = [[Paragraph(c, st["cell_head" if head and i == 0 else "cell"]) if isinstance(c, str) else c
             for c in row] for i, row in enumerate(rows)]
    t = Table(data, colWidths=widths, repeatRows=1 if head else 0)
    style = [("GRID", (0, 0), (-1, -1), 0.5, GRID), ("VALIGN", (0, 0), (-1, -1), "TOP"),
             ("TOPPADDING", (0, 0), (-1, -1), 3.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
             ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]
    if head:
        style.append(("BACKGROUND", (0, 0), (-1, 0), HEAD_BG))
    style += [("BACKGROUND", (0, r), (-1, r), BAD_ROW) for r in bad_rows]
    t.setStyle(TableStyle(style + list(extra)))
    return t


def _p(text, st, style="body"):
    return Paragraph(text, st[style])


def _bullets(items, st, style="bullet"):
    return [Paragraph(x, st[style], bulletText="•") for x in items]


def _figure(fig, width):
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=170, bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    w, h = fig.get_size_inches()
    return Image(buf, width=width, height=width * h / w)


def _join(items):
    items = list(items)
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _sentence(text):
    return text[:1].upper() + text[1:]


# --------------------------------------------------------------------------
# Reading the test
# --------------------------------------------------------------------------
def _age(dob, on):
    if not dob:
        return None
    born = dob if isinstance(dob, date) else datetime.fromisoformat(str(dob)).date()
    return on.year - born.year - ((on.month, on.day) < (born.month, born.day))


def not_completed(s):
    """Titles of the test's scored tasks with no real score: skipped, unfinished, or never reached.
    A task the examiner scored by correction counts as done. Memory (learning) has no points and
    can't be corrected, so it never blocks the report (it would block it for good)."""
    done = {r.task_id for r in s.results if r.completed or r.corrected_at}
    return [TASK_INFO[n][0] for n in s.tasks
            if TASK_IDS[n] not in done and sessions.TASK_MAX_SCORES[TASK_IDS[n]] > 0]


def _data(s):
    report, sheet, patient = sessions._report(s)
    full = report["max_total"] == sessions.FULL_TEST_POINTS
    bonus = sheet["education_bonus"] if full else 0
    total = min(report["max_total"], report["total"] + bonus)
    tasks = []
    for n in s.tasks:
        r = report["tasks"].get(TASK_IDS[n])
        if r is not None:
            tasks.append({"n": n, "id": TASK_IDS[n], "title": TASK_INFO[n][0], "r": r})
    by_n = {t["n"]: t["r"] for t in tasks}
    domains = []
    for key, letter, name, numbers, colour in DOMAINS:
        here = [n for n in numbers if n in by_n]
        if here:
            domains.append({"key": key, "letter": letter, "name": name, "colour": colour, "tasks": here,
                            "score": sum(by_n[n]["score"] for n in here),
                            "max": sum(by_n[n]["max_score"] for n in here)})
    mx = report["max_total"]
    # below the normal range: under 26/30, or the same share of a shorter test's points
    concern = total < NORMAL_CUTOFF if full else (mx > 0 and total / mx < NORMAL_CUTOFF / 30)
    on = s.started_at.date()
    return {"s": s, "report": report, "sheet": sheet, "patient": patient, "full": full, "bonus": bonus,
            "raw": report["total"], "total": total, "max": mx, "tasks": tasks, "by_n": by_n,
            "domains": domains, "weak": [x for x in domains if x["score"] < x["max"]], "concern": concern,
            "age": _age(patient.get("date_of_birth"), on), "date": on}


def _missed(crit, labels=None):
    """Names of the items scored 0, e.g. ["numbers", "hands"]."""
    labels = labels or {}
    return [labels.get(k, k.replace("_", " ")) for k, v in (crit or {}).items() if not v]


ANIMALS = {"rhino": "rhinoceros"}
PAIRS = {"train_bicycle": "train–bicycle", "watch_ruler": "watch–ruler"}


def _corrected(r):
    return bool(r.get("corrected_at"))


def _finding(n, r, has_recall):
    """What the test found for one task, from its result (scores, items missed, counts).

    Uses the criteria (which follow an examiner's correction) for what was right or wrong, and the
    details only for counts such as errors or words."""
    d = r.get("details") or {}
    crit = r.get("criteria") or {}
    score, mx = r["score"], r["max_score"]
    full = mx > 0 and score == mx
    if n == 1:
        return ("Intact executive function, set-shifting and visual sequencing" if full else
                "Errors in alternating number-letter sequencing; executive function and set-shifting need follow-up")
    if n == 2:
        return ("Intact visuoconstructional ability and 3-D spatial planning" if full else
                "Cube not reproduced accurately; possible visuoconstructional difficulty")
    if n == 3:
        return ("Intact visuospatial planning, executive function and time concept" if full else
                f"Missed: {', '.join(_missed(crit))}; visuospatial planning or time concept needs follow-up")
    if n == 4:
        return ("Intact confrontation naming and semantic memory" if full else
                f"Not named correctly: {', '.join(_missed(crit, ANIMALS))}; naming needs follow-up")
    if n == 5:
        trials = [t.get("n_recalled") for t in d.get("trials") or [] if t.get("n_recalled") is not None]
        later = "words recalled later in Task 12" if has_recall else "not scored"
        if not r.get("completed"):
            return f"Learning trials not recorded. No points ({later})"
        if not trials:
            return f"No points ({later})"
        enc = "adequate encoding" if trials[-1] >= 4 else "limited encoding of new words"
        return f"Learning trials {' and '.join(f'{t}/5' for t in trials)}: {enc}. No points ({later})"
    if n == 6:
        fwd, bwd = crit.get("digits_forward", 0), crit.get("digits_backward", 0)
        if fwd and bwd:
            return "Intact auditory attention and working memory span (forward and backward)"
        if bwd:
            return "Forward span error, backward span intact; mild isolated lapse in auditory attention"
        if fwd:
            return "Forward span intact, backward span error; possible working-memory difficulty"
        return "Forward and backward span errors; auditory attention and working memory need follow-up"
    if n == 7:
        errors = (d.get("letters_a") or {}).get("errors")
        count = f" ({errors} error{'s' if errors != 1 else ''})" if errors is not None and not _corrected(r) else ""
        return ("Intact sustained attention and vigilance" if full else
                "Reduced sustained attention and vigilance") + count
    if n == 8:
        correct = (d.get("serial7") or {}).get("correct_subtractions")
        count = f" ({correct} correct subtractions)" if correct is not None and not _corrected(r) else ""
        return ("Intact working memory and mental calculation" if full else
                "Reduced working memory and mental calculation") + count
    if n == 9:
        return ("Intact verbal repetition and auditory comprehension" if full else
                f"Repetition errors ({score} of 2 sentences repeated correctly)")
    if n == 10:
        words = d.get("words_counted")
        count = f" ({words} words; cut-off 11)" if words is not None and not _corrected(r) else ""
        return ("Intact phonemic fluency and executive retrieval" if full else
                "Reduced phonemic fluency and executive retrieval") + count
    if n == 11:
        return ("Intact abstract and conceptual reasoning" if full else
                f"Concrete or missing answers: {', '.join(_missed(crit, PAIRS))}")
    if n == 12:
        if full:
            return "Intact delayed episodic memory; no indication of memory impairment"
        return (f"{score} of 5 words recalled (missed: {', '.join(w.upper() for w in _missed(crit))}); "
                "delayed recall needs follow-up")
    if n == 13:
        return ("Fully oriented to time and place" if full else
                f"Not oriented to: {', '.join(_missed(crit))}")
    return ""


def _mark(text, met):
    """Criterion text in green (achieved) or red (missed); None leaves it plain."""
    if met is None:
        return escape(text)
    return f'<font color="{MET if met else MISSED}">{escape(text)}</font>'


def criteria_cell(n, r):
    """The scoring criteria with what this patient achieved in green and what they missed in red."""
    score, mx, crit = r["score"], r["max_score"], r.get("criteria") or {}

    def by_score(lines):          # [(text, points)]: the line that matches the score is marked
        return [_mark(t, score == mx) if p == score else escape(t) for t, p in lines]

    def items(lines):             # [(text, criterion)]: each item marked met or missed
        return [_mark(t, bool(crit[k])) if k in crit else escape(t) for t, k in lines]

    def inline(head, keys, label=str):
        return escape(head) + " " + " · ".join(_mark(label(k), bool(crit[k])) if k in crit else escape(label(k))
                                               for k in keys)

    lines = {
        1: lambda: by_score([("1-A-2-B-3-C-4-D-5-E with no crossing lines: 1pt", 1),
                             ("Any error not immediately self-corrected: 0pts", 0)]),
        2: lambda: by_score([("3-D figure, all lines drawn, no extra lines, lines roughly parallel and "
                              "of similar length: 1pt", 1), ("Any criterion missed: 0pts", 0)]),
        3: lambda: items([("Contour (circle, minor distortion acceptable): 1pt", "contour"),
                          ("Numbers (all 12, in order, placed correctly): 1pt", "numbers"),
                          ("Hands (two hands at 11:10, hour hand shorter): 1pt", "hands")]),
        4: lambda: items([("Lion: 1pt", "lion"), ("Rhinoceros: 1pt", "rhino"), ("Camel (or dromedary): 1pt", "camel")]),
        5: lambda: [escape("Two learning trials of five words"), escape("No points (recalled again in Task 12)")],
        6: lambda: items([("Forward, 5 digits in order: 1pt", "digits_forward"),
                          ("Backward, 3 digits in reverse order: 1pt", "digits_backward")]),
        7: lambda: by_score([("0 or 1 error: 1pt", 1), ("2 or more errors: 0pts", 0)]),
        8: lambda: by_score([("4 or 5 correct subtractions: 3pts", 3), ("2 or 3 correct: 2pts", 2),
                             ("1 correct: 1pt", 1), ("None correct: 0pts", 0)]),
        9: lambda: items([("Sentence 1 repeated exactly: 1pt", "sentence_1"),
                          ("Sentence 2 repeated exactly: 1pt", "sentence_2")]),
        10: lambda: by_score([("11 or more F-words in 60 seconds: 1pt", 1), ("10 or fewer: 0pts", 0)]),
        11: lambda: items([("Train–bicycle (means of transport): 1pt", "train_bicycle"),
                           ("Watch–ruler (measuring instruments): 1pt", "watch_ruler")])
        + [escape("Concrete answers: 0pts")],
        12: lambda: [escape("Each word recalled without cues: 1pt"),
                     inline("", ["face", "velvet", "church", "daisy", "red"], str.upper).strip()],
        13: lambda: [inline("1pt each:", ["date", "month", "year", "day", "place", "city"]),
                     escape("The exact date and place are required")],
    }
    return "<br/>".join(lines[n]())


# --------------------------------------------------------------------------
# Interpretation per domain, written from the results (the professor's model text)
# --------------------------------------------------------------------------
def _degree(score, mx):
    p = score / mx
    return "a significant" if p == 0 else "a marked" if p < .5 else "a moderate" if p < .75 else "a mild"


def interpret(dom, d):
    """The domain's interpretation as a list of ("p", text) and ("ul", [items]) parts."""
    by_n = d["by_n"]
    lost = lambda n: n in by_n and by_n[n]["score"] < by_n[n]["max_score"]     # noqa: E731
    kept = lambda n: n in by_n and not lost(n)                                 # noqa: E731
    crit = lambda n: by_n[n].get("criteria") or {}                             # noqa: E731
    return {"exec": _interpret_exec, "language": _interpret_language, "attention": _interpret_attention,
            "memory": _interpret_memory, "abstraction": _interpret_abstraction,
            "orientation": _interpret_orientation}[dom["key"]](dom, d, lost, kept, crit)


def _interpret_exec(dom, d, lost, kept, crit):
    by_n = d["by_n"]
    if dom["score"] == dom["max"]:
        did = {1: "completed the alternating trail", 2: "copied the cube", 3: "drew the clock correctly"}
        return [("p", f"Executive functioning and visuospatial abilities appear preserved. The patient "
                      f"{_join(did[n] for n in dom['tasks'])}, suggesting intact:"),
                ("ul", ["Planning and organization.", "Visual sequencing and cognitive flexibility.",
                        "Visuospatial construction."])]
    out = [("p", f"There is {_degree(dom['score'], dom['max'])} weakness in visuospatial construction "
                 "and executive functioning.")]
    if lost(1):
        out += [("p", "The inability to complete the trail-making task may suggest difficulty with:"),
                ("ul", ["Cognitive flexibility.", "Mental sequencing.", "Switching between tasks or concepts.",
                        "Planning and organization."])]
    drawn = []
    if lost(2):
        drawn.append("copy the cube")
    if lost(3):
        missed = _missed(crit(3))
        drawn.append("complete the clock drawing" if by_n[3]["score"] == 0
                     else f"draw the clock's {_join(missed)} correctly")
    if drawn:
        areas = ["Visuospatial processing.", "Visual organization.", "Constructional abilities.",
                 "Executive planning."]
        if lost(3) and "hands" in _missed(crit(3)):
            areas.append("Conceptual understanding of time (setting the hands to ten past eleven).")
        out += [("p", f"The inability to {_join(drawn)} may indicate difficulties with:"), ("ul", areas)]
    intact = [TASK_NAME[n].lower() for n in dom["tasks"] if kept(n)]
    if intact:
        out.append(("p", f"Performance on the {_join(intact)} was intact."))
    out.append(("p", "These findings may be associated with dysfunction in frontal-subcortical and parietal "
                     "networks."))
    return out


def _interpret_language(dom, d, lost, kept, crit):
    by_n = d["by_n"]
    words = (by_n.get(10, {}).get("details") or {}).get("words_counted")
    if dom["score"] == dom["max"]:
        did = {4: "named all three animals", 9: "repeated both sentences exactly",
               10: "produced 11 or more words beginning with F in one minute"}
        return [("p", f"Naming and language appear preserved. The patient {_join(did[n] for n in dom['tasks'])}, "
                      "suggesting intact:"),
                ("ul", [x for n, x in ((4, "Confrontation naming and lexical retrieval."),
                                       (9, "Auditory-verbal repetition."), (10, "Phonemic verbal fluency."))
                        if n in dom["tasks"]])]
    weak, detail = [], []
    if lost(4):
        weak.append("confrontation naming")
        detail.append(f"named {by_n[4]['score']} of 3 animals (not named: {_join(_missed(crit(4), ANIMALS))})")
    if lost(9):
        weak.append("sentence repetition")
        detail.append(f"repeated {by_n[9]['score']} of 2 sentences exactly")
    if lost(10):
        weak.append("phonemic verbal fluency")
        if words is not None and not _corrected(by_n[10]):
            detail.append(f"produced {words} F-words in one minute (11 needed)")
    out = [("p", f"The patient demonstrates some difficulty with {_join(weak)}"
                 + (f": the patient {_join(detail)}." if detail else "."))]
    intact = [x for n, x in ((4, "confrontation naming"), (9, "sentence repetition"),
                             (10, "phonemic verbal fluency")) if kept(n)]
    if intact:
        out.append(("p", f"However, {_join(intact)} {'remains' if len(intact) == 1 else 'remain'} intact."))
    pattern = []
    if lost(4):
        pattern += ["Mild impairment in lexical retrieval." if by_n[4]["score"] >= 2
                    else "Impairment in lexical retrieval.", "Possible difficulties with semantic access."]
    if lost(9):
        pattern.append("Reduced accuracy of auditory-verbal repetition, which also depends on attention and hearing.")
    if lost(10):
        pattern.append("Reduced phonemic fluency (generating words to a rule), which relies on executive retrieval.")
    elif kept(10):
        pattern.append("Relatively preserved phonemic verbal fluency.")
    out += [("p", "This pattern may suggest:"), ("ul", pattern),
            ("p", "The findings should be interpreted cautiously because naming and language performance can "
                  "also be influenced by language proficiency, cultural familiarity, and educational background.")]
    return out


def _interpret_attention(dom, d, lost, kept, crit):
    by_n = d["by_n"]
    out = []
    if 6 in by_n:
        fwd, bwd = crit(6).get("digits_forward", 0), crit(6).get("digits_backward", 0)
        if fwd and bwd:
            out.append(("p", "Basic auditory attention and working memory span appear relatively preserved, as "
                             "demonstrated by intact digit span performance."))
        elif fwd:
            out.append(("p", "Forward digit span was intact but backward span was not, suggesting reduced "
                             "working-memory capacity with a preserved basic attention span."))
        elif bwd:
            out.append(("p", "Backward digit span was intact but forward span was not, so an isolated lapse in "
                             "auditory attention is possible."))
        else:
            out.append(("p", "Both forward and backward digit span were failed, suggesting a reduced auditory "
                             "attention span and working memory."))
    weak, detail, pattern = [], [], []
    if lost(7):
        weak.append("sustained attention")
        errors = ((by_n[7].get("details") or {}).get("letters_a") or {}).get("errors")
        if errors is not None and not _corrected(by_n[7]):
            detail.append(f"made {errors} errors on the letter-tapping task")
        pattern += ["Reduced attentional consistency.", "Mild difficulty with concentration."]
    if lost(8):
        weak.append("mental calculation")
        correct = ((by_n[8].get("details") or {}).get("serial7") or {}).get("correct_subtractions")
        if correct is not None and not _corrected(by_n[8]):
            detail.append(f"gave {correct} correct serial 7 subtractions")
        pattern.append("Reduced efficiency in mental manipulation of information.")
    if weak:
        start = "However, the" if out and dom["score"] > 0 and kept(6) else "The"
        out += [("p", f"{start} patient demonstrates some difficulty with {_join(weak)}"
                      + (f": the patient {_join(detail)}." if detail else ".")),
                ("p", "This may suggest:"), ("ul", pattern)]
    elif dom["score"] == dom["max"]:
        out.append(("p", "Sustained attention (letter tapping) and mental calculation (serial 7s) were also intact."))
    return out


def _interpret_memory(dom, d, lost, kept, crit):
    r = d["by_n"][12]
    n = r["score"]
    missed = [w.upper() for w in _missed(crit(12))]
    words = {5: "five", 4: "four", 3: "three", 2: "two", 1: "one", 0: "none"}[n]
    level = ("preserved" if n == 5 else "relatively preserved" if n == 4 else "reduced" if n >= 2
             else "markedly reduced")
    recalled = ("all five words recalled independently" if n == 5 else
                f"{words} out of five words recalled independently" + (f" (missed: {', '.join(missed)})" if missed else ""))
    out = [("p", f"Delayed recall is {level}, with {recalled}.")]
    trials = [t.get("n_recalled") for t in ((d["by_n"].get(5) or {}).get("details") or {}).get("trials") or []
              if t.get("n_recalled") is not None]
    if trials:
        out.append(("p", f"During the learning trials the patient repeated {' and '.join(f'{t}/5' for t in trials)} "
                         "words."
                         + (" The low learning-trial recall suggests that part of the difficulty may lie in "
                            "encoding (taking in) the words, not only in later retrieval." if trials[-1] < 4 and n < 5
                            else " As the words were learned well, the loss at delayed recall points to difficulty "
                                 "retaining or retrieving them." if n <= 3 else "")))
    if n >= 4:
        out.append(("p", "This suggests that the patient retains a substantial ability to encode and retrieve "
                         "newly learned information."))
    if n < 5:
        out += [("p", f"{'However, it' if n >= 4 else 'It'} is important to distinguish between:"),
                ("ul", ["Memory encoding.", "Memory storage.", "Memory retrieval."]),
                ("p", "The MoCA delayed recall score alone cannot establish whether there is an underlying memory "
                      "storage or retrieval deficit. Recognition and category-cued recall results would provide "
                      "additional information; they were not recorded in this test.")]
    return out


def _interpret_abstraction(dom, d, lost, kept, crit):
    areas = ["Conceptual reasoning.", "Categorization.", "Abstract thinking."]
    if dom["score"] == dom["max"]:
        return [("p", "Abstract reasoning appears preserved."),
                ("p", "The patient successfully identified conceptual similarities between the presented items, "
                      "suggesting intact:"), ("ul", areas)]
    missed = _missed(crit(11), PAIRS)
    if dom["score"] > 0:
        right = [v for k, v in PAIRS.items() if (crit(11)).get(k)]
        head = (f"Abstract reasoning is partially preserved. The patient identified the similarity for "
                f"{_join(right)} but gave a concrete or incorrect answer for {_join(missed)}, which may suggest "
                "mild difficulty with:")
    else:
        head = ("Abstract reasoning appears reduced. The patient gave concrete or incorrect answers for both pairs "
                f"({_join(PAIRS.values())}), which may suggest difficulty with:")
    return [("p", head), ("ul", areas),
            ("p", "Answers to similarities can also be influenced by education and cultural background.")]


def _interpret_orientation(dom, d, lost, kept, crit):
    if dom["score"] == dom["max"]:
        return [("p", "The patient is fully oriented to time and place, correctly giving the date, month, year, "
                      "day, place and city.")]
    missed = _missed(crit(13))
    time = [m for m in missed if m in ("date", "month", "year", "day")]
    place = [m for m in missed if m in ("place", "city")]
    to = _join((["time"] if time else []) + (["place"] if place else [])) or "time or place"
    return [("p", f"The patient demonstrates {'partial' if dom['score'] > 0 else 'marked'} disorientation to "
                  f"{to} (incorrect: {', '.join(missed)})."),
            ("p", "This finding deserves further clinical assessment."),
            ("p", "Orientation difficulties may occur in several neurological and medical conditions and should be "
                  "interpreted alongside the patient's baseline functioning and clinical history.")]


# --------------------------------------------------------------------------
# Clinical impression
# --------------------------------------------------------------------------
def _impression(d):
    total, mx = d["total"], d["max"]
    if not d["full"]:
        pct = round(100 * total / mx) if mx else 0
        return (f"Partial MoCA: {total}/{mx} ({pct}%). Only the selected tasks were given, so the 30-point "
                "ranges and the cut-off of 26 do not apply. Each task and domain is interpreted on its own; give "
                "the full MoCA for an overall screening score.")
    low, high, meaning, _ = _band(total)
    text = (f"MoCA total of {total} / 30, within the range {low}–{high} commonly associated with "
            f"{meaning.lower()} on screening.")
    if d["weak"]:
        text += (f" Points were lost in {len(d['weak'])} of {len(d['domains'])} domains: "
                 f"{_join(DOMAIN_FOCUS[x['key']][1] for x in d['weak'])}.")
    if 23 <= total <= 25:
        text += (" Scores of 23 to 25 fall in the zone where the research cut-offs disagree (see the score range "
                 "note), so this result needs to be read together with the patient's age, education and history.")
    return text


# --------------------------------------------------------------------------
# Recommendations: specific to this patient, each a direct action with the score it comes from
# --------------------------------------------------------------------------
# The clinic's own prompt, word for word. {case_data} and {retrieved_chunks} are filled in below.
RECS_PROMPT = """Write 3–5 recommendations for this patient's MoCA case.

Rules:
- Base every recommendation on this patient's actual results, and mention the specific score or finding it comes from.
- Do not use "if", "when", "should", "as needed", or "consider". State each one as a direct action.
- Start each recommendation with an action verb (Repeat, Refer, Arrange, Assess).
- No generic advice that would fit any patient.
- Do not add anything that is not in the case.

Case:
{case_data}

Context:
{retrieved_chunks}"""

RECS_SYSTEM = ("You write the recommendations of a MoCA screening report for the examiner who gave the test. "
               "Refer to the patient by their patient ID, never by name. Reply with a numbered list and nothing else.")
BANNED_WORDS = re.compile(r"\b(if|when|should|as needed|consider)\b", re.IGNORECASE)
MANUAL_PASSAGES = 6

# one direct action per weak domain; the domain's score is added after it
REC_BY_DOMAIN = {
    "exec": "Assess executive function and visuospatial skills in more depth with the Trail Making Test part B",
    "language": "Arrange a formal language assessment with a hearing and vision check",
    "attention": "Repeat the digit span and serial 7s items at the next visit to check the attention result",
    "memory": "Refer for a full neuropsychological memory evaluation with recognition and cued recall",
    "abstraction": "Assess abstract reasoning further with a similarities test",
    "orientation": "Assess orientation and day-to-day functioning in a clinical interview",
}


def _rule_recommendations(d):
    """3–5 recommendations from the results alone, following the same rules as the AI's."""
    total, mx = d["total"], d["max"]
    recs = []
    if not d["full"]:
        recs.append(f"Give the full 13-task MoCA to obtain a total out of 30 (this test covered {mx} points)")
    elif total < NORMAL_CUTOFF:
        recs.append(f"Repeat the MoCA in 6 to 12 months with an alternate version to measure change "
                    f"(total {total}/30, below the normal cut-off of 26)")
    else:
        recs.append(f"Record this result as the patient's cognitive baseline (total {total}/30, within the "
                    "normal range of 26 to 30)")
    weak = sorted(d["weak"], key=lambda x: x["score"] / x["max"])          # the weakest domain first
    recs += [f"{REC_BY_DOMAIN[x['key']]} ({x['name']} {x['score']}/{x['max']})" for x in weak]
    if d["full"] and total >= NORMAL_CUTOFF:
        recs.append(f"Repeat the MoCA in 12 months and compare it with this baseline of {total}/30")
    if len(recs) < 3:
        recs.append(f"Review the test's recordings and drawings to confirm the automatic scores (total {total}/{mx})")
    return recs[:5]


def evidence_recommendations(d):
    """The professor's recommendation list, kept to the items this patient's results call for.
    Each: (category, intervention, details, frequency, expected outcome, reference key)."""
    weak = d["weak"]
    rows = []
    if d["concern"]:
        focus = _join(DOMAIN_FOCUS[x["key"]][1] for x in weak) or "overall cognitive functioning"
        rows += [
            ("Further assessment", "Comprehensive neuropsychological evaluation",
             f"To characterise the patient's cognitive functioning in more depth, particularly {focus}. A screening "
             "test alone cannot establish a diagnosis.", "Once, at the next opportunity",
             "A detailed cognitive profile to guide diagnosis and support", "atri2025_instruments"),
            ("Medical referral", "Referral to a neurologist or cognitive disorders specialist",
             "To investigate potential underlying neurological or medical contributors to the difficulties found.",
             "After this screening", "Underlying causes identified or ruled out", "atri2025_primary"),
        ]
        if weak:
            rows.append(("Cognitive rehabilitation", "Goal-directed cognitive rehabilitation",
                         f"With particular emphasis on {_join(DOMAIN_FOCUS[x['key']][0] for x in weak)}: structured "
                         "cognitive exercises and meaningful everyday activities. It aims to improve everyday "
                         "functioning and independence rather than test scores.",
                         "To be set by the treating clinician or therapist",
                         "Better everyday functioning and independence", "nice_ng97"))
        if any(x["key"] in ("exec", "attention", "memory", "orientation") for x in weak):
            rows.append(("Compensatory strategies", "Memory and organisation aids",
                         "Calendars, reminders, written instructions, a memory notebook and a consistent daily "
                         "routine to support everyday functioning and independence.", "Daily, ongoing",
                         "Fewer everyday lapses; more independence", "nice_ng97"))
        rows += [
            ("Daily functioning", "Assessment of activities of daily living (ADL) and instrumental activities of "
             "daily living (IADL)", "To determine how far the difficulties affect functional independence, for "
             "example managing medication, money, cooking and transport.",
             "Once, with a family member or carer where possible", "The level of support needed is known",
             "atri2025_primary"),
            ("Family and carers", "Education and support for family members or carers",
             "Explain the patient's cognitive profile; encourage structured support, clear communication and help "
             "with complex activities when necessary.", "At feedback, then ongoing",
             "Carers able to support the patient", "nice_ng97"),
            ("Medical review", "Evaluation of reversible or contributing factors",
             "Medication effects, mood disturbances, sleep problems, hearing and vision, and relevant metabolic or "
             "nutritional abnormalities (for example vitamin B12 deficiency or thyroid disease).",
             "Early, alongside the referral", "Treatable contributors found and addressed", "atri2025_primary"),
        ]
    rows.append(("Monitoring", "Periodic monitoring of cognitive functioning",
                 "Repeat the MoCA with an alternate version. A change of a point or two can fall within ordinary "
                 "test–retest variation and practice effects, so judge change against reliable-change data rather "
                 "than any single difference.",
                 "Every 6 to 12 months" if d["concern"] else "Every 12 months, or sooner with new concerns",
                 "Change over time measured; further support guided", "ratcliffe2024"))
    return rows


GENERAL_GUIDANCE = [
    "A healthy lifestyle: regular physical activity, adequate sleep, balanced nutrition, cognitive stimulation "
    "and social engagement.",
    "Report new or worsening problems with memory, thinking or daily activities to the treating clinician.",
]


def _manual_context(d):
    """The manual and reference passages that best match this patient's weaker domains (the prompts' context)."""
    weak = [DOMAIN_FOCUS[x["key"]][1] for x in d["weak"]]
    query = ("MoCA cutoff interpretation impairment referral assessment " + " ".join(weak)) if d["concern"] \
        else "MoCA normal score interpretation follow-up " + " ".join(weak)
    try:
        passages = manual.library().search(query, k=MANUAL_PASSAGES)
    except Exception as e:                 # no manuals here: the case alone still works
        log.error("report: manual search failed: %s", e)
        passages = []
    if not passages:
        return "No manual passages available."
    return "\n\n".join(f"[{i}] {p.source}, page {p.page}: {p.text[:700]}" for i, p in enumerate(passages, start=1))


def _parse_recommendations(text):
    return [m.group(1).strip() for m in re.finditer(r"^\s*\d+[.)]\s+(.+)$", text or "", re.MULTILINE)]


def _follows_rules(recs):
    return 3 <= len(recs) <= 5 and all(r[:1].isupper() and not BANNED_WORDS.search(r) for r in recs)


def _ai_recommendations(d):
    """The clinic's prompt, answered by the AI and checked against its rules. None if it can't be done."""
    if ai.provider() is None:
        return None
    prompt = RECS_PROMPT.replace("{case_data}", _summary_prompt(d)).replace("{retrieved_chunks}", _manual_context(d))
    for _ in range(2):
        try:
            recs = _parse_recommendations(ai.complete(RECS_SYSTEM, prompt))
        except Exception as e:
            log.error("report recommendations failed: %s", e)
            return None
        if _follows_rules(recs):
            return recs
        prompt += ("\n\nYour last answer broke the rules. Reply again with 3 to 5 numbered recommendations "
                   "that follow every rule above.")
    log.error("report recommendations: the AI's answer broke the rules twice, using the rule-based list")
    return None


# --------------------------------------------------------------------------
# AI summary
# --------------------------------------------------------------------------
SUMMARY_SYSTEM = """You write the clinical summary section of a Montreal Cognitive Assessment (MoCA)
report for the examiner who gave the test. Use only the results provided.

Write these parts, each starting with its label in double asterisks on its own line:
**Clinical summary**, then one part per cognitive domain given in the results, labelled with the
domain's letter and name exactly as given (for example **A. Executive Functioning and Visuospatial
Abilities**), then **Normal functions** and **Clinical interpretation**. Don't write
recommendations: they are written separately.

- Refer to the patient by their patient ID, never by name.
- This is a screening test scored automatically and checked by the examiner: describe findings
  and what they may suggest, don't state a diagnosis.
- In each domain part, give the domain score and the task scores, then what the pattern may suggest.
- Domain scores rest on few items, so word domain findings as tentative.
- Reference passages from the MoCA manuals and research papers follow the results. Use them only to
  support interpretation, cite one you use as (author, year) or (manual name), and never take
  facts about the patient from them.
- Plain prose, no tables, about 350 to 550 words."""


def _summary_prompt(d):
    lines = [f"Patient ID: {d['s'].patient_id}",
             f"Age: {d['age'] if d['age'] is not None else 'unknown'}, sex: {d['patient'].get('sex') or 'unknown'}, "
             f"years of education: {d['patient'].get('education_years') if d['patient'].get('education_years') is not None else 'unknown'}",
             f"Total: {d['total']}/{d['max']}" + (f" (raw {d['raw']} + {d['bonus']} education point)" if d["bonus"] else ""),
             "Domains:"]
    for x in d["domains"]:
        lines.append(f"- {x['letter']}. {x['name']}: {x['score']}/{x['max']} ("
                     + ", ".join(f"{TASK_NAME[n]} {d['by_n'][n]['score']}/{d['by_n'][n]['max_score']}"
                                 for n in x["tasks"]) + ")")
    lines.append("Tasks:")
    for t in d["tasks"]:
        r = t["r"]
        crit = ", ".join(f"{k}={v}" for k, v in (r.get("criteria") or {}).items())
        lines.append(f"- {t['title']}: {r['score']}/{r['max_score']}. {r.get('reason') or ''}"
                     + (f" Criteria: {crit}." if crit else ""))
    return "\n".join(lines)


def _ai_summary(d):
    if ai.provider() is None:
        return None
    try:
        prompt = f"{_summary_prompt(d)}\n\nReference passages:\n{_manual_context(d)}"
        return ai.complete(SUMMARY_SYSTEM, prompt) or None
    except Exception as e:                 # the report is still useful without the summary
        log.error("report summary failed: %s", e)
        return None


def _summary_paragraphs(text, st):
    out = []
    for block in text.split("\n"):
        block = block.strip()
        if not block:
            continue
        heading = block.startswith("**") and block.endswith("**") and block.count("**") == 2
        safe = escape(block)
        while "**" in safe:                 # **bold** -> <b>bold</b>
            safe = safe.replace("**", "<b>", 1).replace("**", "</b>", 1) if safe.count("**") >= 2 \
                else safe.replace("**", "")
        out.append(Paragraph(safe, st["domain" if heading else "body"]))
    return out


# --------------------------------------------------------------------------
# Charts
# --------------------------------------------------------------------------
def _level(score, mx):
    if mx == 0:
        return "Not scored", "#cfcfcf"
    p = score / mx
    return (("Excellent", "#4caf50") if p == 1 else ("Good", "#8bc34a") if p >= .67
            else ("Moderate", "#ffc107") if p >= .5 else ("Poor", "#ff9800") if p > 0 else ("Very Poor", "#f44336"))


def _domain_chart(d):
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.2), gridspec_kw={"width_ratios": [1.5, 1]})
    doms = d["domains"][::-1]
    ax = axes[0]
    bars = ax.barh([f"{x['letter']}. {x['name']}" for x in doms], [100 * x["score"] / x["max"] for x in doms],
                   color=[x["colour"] for x in doms], edgecolor="black", linewidth=.6)
    for b, x in zip(bars, doms):
        ax.text(b.get_width() + 1.5, b.get_y() + b.get_height() / 2, f"{x['score']}/{x['max']}", va="center", fontsize=9)
    ax.set_xlim(0, 115)
    ax.axvline(100, color="#888", ls="--", lw=.8)
    ax.set_xlabel("Score (% of maximum)")
    ax.tick_params(axis="y", labelsize=8)
    ax.set_title("Cognitive Domain Profile", fontweight="bold")
    ax.grid(axis="x", alpha=.3)

    ax = axes[1]
    ax.set_title(f"Overall Score: {d['total']}/{d['max']}", fontweight="bold")
    rest = max(d["max"] - d["total"], 0)
    colour = _band(d["total"])[3] if d["full"] else "#ff9800"
    ax.pie([d["total"], rest] if d["total"] else [1e-9, max(rest, 1)], colors=[colour, "#eeeeee"],
           labels=["Score", "Remaining"], autopct=lambda p: f"{p:.0f}%" if p > 0.5 else "",
           startangle=90, wedgeprops={"edgecolor": "white"})
    if d["full"]:
        ax.text(0, -1.35, "Normal range: 26 or more", ha="center", fontsize=9, color="#555")
    fig.tight_layout()
    return fig


def _scale_axis(ax, d):
    """The patient's total on the 0-30 scale, with the cut-offs the research discusses."""
    for low, high, meaning, colour in BANDS:
        ax.barh(0, high - low + 1, left=low - .5, color=_tint(colour, .45).rgb(), edgecolor="white")
        ax.text((low + high) / 2, 0, meaning.replace(" cognitive", "\ncognitive"), ha="center", va="center", fontsize=6.5)
    ax.axvline(d["total"], color="black", lw=2.2)
    ax.text(d["total"], .55, f"Patient: {d['total']}", ha="center", fontsize=8, fontweight="bold")
    for cut, side in ((23, "right"), (NORMAL_CUTOFF, "left")):
        ax.axvline(cut - .5, color="#444", ls="--", lw=.8)
        ax.text(cut - .5 + (-.3 if side == "right" else .3), -.62, f"cut-off {cut}", ha=side, fontsize=6.5,
                color="#444")
    ax.set_xlim(-.5, 30.5)
    ax.set_ylim(-.8, .8)
    ax.set_yticks([])
    ax.set_xticks(range(0, 31, 5))
    ax.set_title("Total Score on the MoCA Scale\n(26 = original cut-off; 23 = fewer false positives)", fontsize=10)


def _trends_chart(d):
    scored = [t for t in d["tasks"] if t["r"]["max_score"] > 0]
    fig, axes = plt.subplots(2, 2, figsize=(11, 8))
    fig.suptitle("Performance Trends and Clinical Indicators", fontweight="bold", fontsize=13)

    ax = axes[0][0]
    names = [TASK_NAME[t["n"]] for t in scored]
    vals = [t["r"]["score"] for t in scored]
    maxes = [t["r"]["max_score"] for t in scored]
    lv = [_level(v, m) for v, m in zip(vals, maxes)]
    ax.bar(range(len(scored)), maxes, color="#eeeeee", edgecolor="#999", linewidth=.5, label="Maximum")
    ax.bar(range(len(scored)), vals, color=[c for _, c in lv], edgecolor="black", linewidth=.5)
    for i, (v, m) in enumerate(zip(vals, maxes)):
        ax.text(i, m + .08, f"{v}/{m}", ha="center", fontsize=7)
    ax.set_xticks(range(len(scored)))
    ax.set_xticklabels(names, rotation=50, ha="right", fontsize=7)
    ax.set_ylabel("Points")
    ax.set_title("MoCA Score Distribution\n(Color-coded Performance Levels)", fontsize=10)
    from matplotlib.patches import Patch
    ax.legend(handles=[Patch(color=c, label=n) for n, c in [("Excellent", "#4caf50"), ("Good", "#8bc34a"),
              ("Moderate", "#ffc107"), ("Poor", "#ff9800"), ("Very Poor", "#f44336")]], fontsize=6, loc="upper right")
    ax.set_ylim(0, max(maxes or [1]) + .8)
    ax.grid(axis="y", alpha=.3)

    ax = axes[0][1]
    if d["full"]:
        _scale_axis(ax, d)
    else:
        ax.axis("off")
        ax.text(.5, .5, f"Partial test ({d['total']}/{d['max']}):\nthe 30-point scale does not apply",
                ha="center", va="center", fontsize=10, color="#555")

    labels = [x["letter"] for x in d["domains"]]
    ax = axes[1][0]
    deficit = [100 * (x["max"] - x["score"]) / x["max"] for x in d["domains"]]
    ax.bar(labels, deficit, color=["#f44336" if v >= 50 else "#ff9800" if v > 0 else "#4caf50" for v in deficit],
           edgecolor="black", linewidth=.5)
    ax.set_ylim(0, 105)
    ax.set_ylabel("Points missed (%)")
    ax.set_title("Clinical Risk Assessment\n(Points Missed per Domain)", fontsize=10)
    ax.grid(axis="y", alpha=.3)

    ax = axes[1][1]
    pri = [0 if x["score"] == x["max"] else 1 if x["score"] / x["max"] >= .67 else 2 if x["score"] / x["max"] >= .34
           else 3 for x in d["domains"]]
    ax.scatter(range(len(pri)), pri, s=120, c=[["#4caf50", "#ffc107", "#ff9800", "#f44336"][p] for p in pri],
               edgecolors="black")
    ax.set_xticks(range(len(pri)))
    ax.set_xticklabels(labels)
    ax.set_yticks(range(4))
    ax.set_yticklabels(["None", "Low", "Medium", "High"])
    ax.set_ylim(-.5, 3.5)
    ax.set_title("Follow-up Priority Matrix\n(Higher = More Urgent)", fontsize=10)
    ax.grid(alpha=.3)
    fig.text(.5, -.01, "Domains: " + "   ".join(f"{x['letter']} = {x['name']}" for x in d["domains"]),
             ha="center", fontsize=7.5, color="#555", wrap=True)
    fig.tight_layout()
    return fig


def _criteria_chart(d):
    rows = [(t["title"], t["r"]["criteria"]) for t in d["tasks"] if t["r"].get("criteria")]
    if not rows:
        return None
    fig, ax = plt.subplots(figsize=(11, .45 * len(rows) + 1.4))
    for y, (title, crit) in enumerate(rows):
        for x, (k, v) in enumerate(crit.items()):
            mx = 3 if k == "serial7" else 1
            ax.add_patch(plt.Rectangle((x, y), .95, .85, color="#4caf50" if v >= mx else "#ffc107" if v else "#f44336"))
            ax.text(x + .47, y + .42, f"{k.replace('_', ' ')}\n{v}/{mx}", ha="center", va="center", fontsize=6.5)
    ax.set_xlim(0, max(len(c) for _, c in rows))
    ax.set_ylim(len(rows), 0)
    ax.set_yticks([i + .42 for i in range(len(rows))])
    ax.set_yticklabels([t for t, _ in rows], fontsize=8)
    ax.set_xticks([])
    ax.set_title("Item-Level Analysis (green = full marks, amber = partial, red = missed)", fontweight="bold", fontsize=10)
    for side in ("top", "right", "bottom"):
        ax.spines[side].set_visible(False)
    fig.tight_layout()
    return fig


def _drawings(d):
    """The patient's drawings (trail making, cube, clock photos), when they can be found."""
    out = []
    s = d["s"]
    for r in sorted(s.results, key=lambda r: r.task_id):
        for f in r.evidence_files or []:
            name = Path(f).name
            if not name.lower().endswith((".png", ".jpg", ".jpeg")):
                continue
            path = Path(s.folder) / name
            data = path.read_bytes() if path.is_file() else storage.download(s.folder, name)
            if data:
                out.append((r.task_id, name, _shrink(data)))
    return out[:6]


DRAWING_MAX_PX = 1000     # printed about 80 mm wide, so this is still sharp


def _shrink(data):
    """A smaller JPEG of a photo. Full-size camera PNGs are about 2 MB each and pushed the PDF past
    Vercel's 4.5 MB response limit."""
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return data
    h, w = img.shape[:2]
    if w > DRAWING_MAX_PX:
        img = cv2.resize(img, (DRAWING_MAX_PX, round(h * DRAWING_MAX_PX / w)), interpolation=cv2.INTER_AREA)
    ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return jpg.tobytes() if ok else data


def _task_line(t):
    r = t["r"]
    status = "no points" if r["max_score"] == 0 else f"{r['score']}/{r['max_score']}"
    reason = (r.get("reason") or "").rstrip(".")
    if r.get("corrected_at"):
        reason += f". Corrected by the examiner: {r.get('correction_note') or 'no note'}"
    return escape(f"{t['title']} ({status}): {reason or 'no details'}.")


# --------------------------------------------------------------------------
# The document, section by section
# --------------------------------------------------------------------------
def _patient_block(d, st):
    s = d["s"]
    total = f"{d['total']} / {d['max']}"
    if d["full"]:
        total += f" — {_band(d['total'])[2]}"
    if d["bonus"]:
        total += f" ({d['raw']} + 1 education point)"
    examiner = ", ".join(x for x in (s.examiner.name, s.examiner.title) if x)
    rows = [("Patient name", d["patient"].get("name") or ""), ("Patient ID", str(s.patient_id)),
            ("Age / Sex", f"{d['age'] if d['age'] is not None else '-'} / {d['patient'].get('sex') or '-'}"),
            ("Education", f"{d['patient'].get('education_years')} years"
             if d["patient"].get("education_years") is not None else "-"),
            ("Assessment date", s.started_at.strftime("%B %d, %Y at %H:%M")),
            ("Examiner", examiner or "-"),
            ("Tasks completed", f"{len(d['tasks'])} of {len(d['tasks'])}"),
            ("Total MoCA score", total)]
    t = Table([[Paragraph(escape(a), st["info"]), Paragraph(escape(b), st["info"])] for a, b in rows],
              colWidths=[48 * mm, PAGE_W - 48 * mm])
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, GRID), ("BACKGROUND", (0, 0), (0, -1), HEAD_BG),
                           ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    return [t]


def _score_scale(d, st):
    """The total's ranges as a coloured scale, the patient's range shaded, then the cut-off note."""
    out = _section("Total score range and meaning", st)
    if not d["full"]:
        return out + [_p(f"Only some tasks were given in this test (maximum {d['max']} points), so the 30-point "
                         "ranges don't apply. The total is "
                         f"{d['total']} / {d['max']}; each task and domain is interpreted on its own below.", st)]
    out.append(_p("The total ranges from 0 to 30; higher numbers indicate better cognitive performance. One point "
                  "is added for 12 years of formal education or less.", st))
    mine = _band(d["total"])
    cells = [Paragraph(f'<font color="{c}">{lo} – {hi}</font><br/>{escape(m)}', st["scale"]) for lo, hi, m, c in BANDS]
    t = Table([cells], colWidths=[PAGE_W / 4] * 4)
    style = [("BOX", (0, 0), (-1, -1), 0.5, GRID), ("INNERGRID", (0, 0), (-1, -1), 0.5, GRID),
             ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 6),
             ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]
    for i, (lo, hi, m, c) in enumerate(BANDS):
        style.append(("LINEABOVE", (i, 0), (i, 0), 2.4, colors.HexColor(c)))
        if (lo, hi) == mine[:2]:
            style.append(("BACKGROUND", (i, 0), (i, 0), _tint(c)))
    t.setStyle(TableStyle(style))
    note = ("Note: 26 is the original cut-off for normal (Nasreddine et al., 2005). At that cut-off the MoCA "
            "detects about 94% of people with mild cognitive impairment but also flags about 41% of people without "
            "it (sensitivity 93.7%, specificity 58.8%); cut-offs of 23 to 25 give the best balance of the two "
            "(Islam et al., 2023), and a cut-off of 23 reduces false positives (Carson et al., 2018). Scores also "
            "fall with older age and fewer years of education (Ratcliffe et al., 2024).")
    if 23 <= d["total"] <= 25:
        note += f" This patient's score of {d['total']} lies in that 23 to 25 zone."
    return out + [t, Spacer(1, 5), _p(note, st)]


def _results_table(d, st):
    has_recall = 12 in d["s"].tasks
    out = _section("Complete MoCA assessment results", st)
    out.append(_p("Rows shaded red lost points. In the scoring criteria, what the patient achieved is shown in "
                  f'<font color="{MET}">green</font> and what was missed in <font color="{MISSED}">red</font>.', st,
                  "note"))
    rows = [["#", "Task", "Score", "Scoring criteria", "What the test measured"]]
    bad = []
    for tk in d["tasks"]:
        r, n = tk["r"], tk["n"]
        score = "No points" if r["max_score"] == 0 else f"{r['score']} / {r['max_score']}"
        if r["max_score"] and r["score"] < r["max_score"]:
            bad.append(len(rows))
        measured = f"{escape(_finding(n, r, has_recall))}.<br/><font size=6.6 color='#666666'>{escape(MEASURES[n])}</font>"
        rows.append([str(n), escape(TASK_NAME[n]), score, criteria_cell(n, r), measured])
    total = f"<b>{d['total']} / {d['max']}</b>"
    meaning = f"<b>{escape(_band(d['total'])[2])}</b>" if d["full"] else "Partial test"
    if d["bonus"]:
        meaning += f" ({d['raw']} + 1 education point)"
    rows.append(["", "<b>MoCA total</b>", total, meaning, ""])
    last = len(rows) - 1
    out.append(_table(rows, [8 * mm, 27 * mm, 16 * mm, 62 * mm, PAGE_W - 113 * mm], st, bad_rows=bad,
                      extra=[("SPAN", (3, last), (4, last)), ("BACKGROUND", (0, last), (-1, last), HEAD_BG)]))
    return out


def _domain_section(d, st):
    out = _section("Interpretation by cognitive domain", st)
    out.append(_p("Each domain groups the MoCA tasks that measure it. Domain scores rest on only a few items and are "
                  "less reliable than the total score (Ratcliffe et al., 2024), so they describe this test's pattern "
                  "of performance and are best treated as hypotheses for fuller assessment, not as diagnoses.",
                  st, "note"))
    for dom in d["domains"]:
        colour = MISSED if dom["score"] < dom["max"] else MET
        part = [Paragraph(f"{dom['letter']}. {escape(dom['name'])}", st["domain"]),
                _p(f'<b>Score:</b> <font color="{colour}"><b>{dom["score"]}/{dom["max"]}</b></font>', st, "indent")]
        if len(dom["tasks"]) > 1 or dom["key"] == "memory":
            part.append(_p("<b>Tasks:</b>" if len(dom["tasks"]) > 1 else "<b>Task:</b>", st, "indent"))
            for n in dom["tasks"]:
                r = d["by_n"][n]
                c = MISSED if r["score"] < r["max_score"] else "#000000"
                part += _bullets([f'{TASK_NAME[n]}: <font color="{c}">{r["score"]}/{r["max_score"]}</font>'], st)
        part.append(_p("<b>Interpretation:</b>", st, "indent"))
        for kind, value in interpret(dom, d):
            part += ([_p(escape(value), st, "indent")] if kind == "p"
                     else _bullets([escape(v) for v in value], st))
        out.append(KeepTogether(part[:4]))
        out += part[4:]
    return out


def _analysis(d, st, rule_recs):
    out = _section("Technical medical analysis & clinical impression", st)
    out += [_p("CLINICAL IMPRESSION:", st, "label"), _p(escape(_impression(d)), st, "indent"),
            _p("<i>A screening result from the MoCA scores only. It supports, but does not replace, a diagnosis by a "
               "qualified professional after full clinical assessment.</i>", st, "note"),
            _p("CURRENT PROBLEMS IDENTIFIED:", st, "label")]
    problems = []
    for x in d["weak"]:
        parts = ", ".join(f"{TASK_NAME[n].lower()} {d['by_n'][n]['score']}/{d['by_n'][n]['max_score']}"
                          for n in x["tasks"] if d["by_n"][n]["score"] < d["by_n"][n]["max_score"])
        problems.append(f"<b>{escape(_sentence(DOMAIN_FOCUS[x['key']][1]))}</b> - {x['score']}/{x['max']}: {escape(parts)}")
    out += _bullets(problems or ["No points were lost in any assessed domain."], st)
    out += [_p("MEDICAL RECOMMENDATION STRATEGIES:", st, "label"),
            _p("Direct actions chosen from this patient's MoCA findings, for the treating clinician to review.",
               st, "note")]
    out += _bullets([escape(r) for r in rule_recs], st)
    return out


def _evidence_section(d, st):
    out = _section("Evidence-based cognitive recommendations", st)
    out += [_p("STRENGTH AREAS TO MAINTAIN:", st, "label")]
    strong = [tk for tk in d["tasks"] if tk["r"]["max_score"] and tk["r"]["score"] == tk["r"]["max_score"]]
    if strong:
        rows = [["Task", "Result", "What this means"]]
        rows += [[f"{tk['n']} {escape(TASK_NAME[tk['n']])}", f"{tk['r']['score']} / {tk['r']['max_score']} - full marks",
                  escape(STRENGTH[tk["n"]])] for tk in strong]
        out.append(_table(rows, [42 * mm, 34 * mm, PAGE_W - 76 * mm], st))
    else:
        out.append(_p("No task was completed with full marks.", st, "indent"))
    out += [_p("RECOMMENDED INTERVENTIONS:", st, "label")]
    rows = [["Category", "Specific intervention", "Frequency & timing", "Expected outcome"]]
    for category, title, text, freq, outcome, ref in evidence_recommendations(d):
        cell = [Paragraph(f"<b>{escape(title)}</b><br/>{escape(text)}", st["cell"]),
                Paragraph(f"Source: {escape(references.BY_KEY[ref]['short'])}", st["cell_small"])]
        rows.append([escape(category), cell, escape(freq), escape(outcome)])
    out.append(_table(rows, [30 * mm, 78 * mm, 34 * mm, PAGE_W - 142 * mm], st))
    return out


def _ai_section(d, st, rule_recs):
    out = _section("AI-generated clinical summary & recommendations", st)
    summary = _ai_summary(d)
    if not summary:
        return out + [_p("The AI summary isn't available for this report (no AI key is set, or the service couldn't "
                         "be reached). All other sections are complete.", st)]
    out += _summary_paragraphs(summary, st)
    recs = _ai_recommendations(d) or rule_recs
    out += [Paragraph("Recommendations", st["domain"])]
    out += [_p(f"{i}. {escape(r)}", st) for i, r in enumerate(recs, start=1)]
    out.append(_p(f"Written by the AI model {escape(ai.model_name() or '')} from this test's scores only, using the "
                  "MoCA manuals and research references in the knowledge base. To be reviewed by the examiner.",
                  st, "note"))
    return out


def _graphs(d, st):
    out = [PageBreak()] + _section("Graph analysis and performance assessment", st)
    out += [_p("The following graphs show performance for each cognitive domain and task based on the scored "
               "results.", st), _figure(_domain_chart(d), PAGE_W)]
    crit_fig = _criteria_chart(d)
    if crit_fig:
        out += [Spacer(1, 8), _figure(crit_fig, PAGE_W)]
    out += [PageBreak(), _figure(_trends_chart(d), PAGE_W)]
    drawings = _drawings(d)
    if drawings:
        out += _section("Patient drawings", st)
        cells = []
        for task_id, name, data in drawings:
            try:
                img = Image(io.BytesIO(data))
                ratio = img.imageHeight / img.imageWidth
                img.drawWidth, img.drawHeight = 80 * mm, 80 * mm * ratio
                if img.drawHeight > 75 * mm:
                    img.drawHeight, img.drawWidth = 75 * mm, 75 * mm / ratio
                # a plain list: KeepTogether reports a huge height to force a page break, which a table
                # cell takes literally (LayoutError on every test with a cube or clock photo)
                cells.append([img, Paragraph(escape(name), st["cell"])])
            except Exception as e:
                log.error("report: could not add %s: %s", name, e)
        grid = [cells[i:i + 2] + [""] * (2 - len(cells[i:i + 2])) for i in range(0, len(cells), 2)]
        if grid:
            out += [Table(grid, colWidths=[PAGE_W / 2] * 2)]
    out += _section("Task-by-task scoring notes", st)
    out += _bullets([_task_line(tk) for tk in d["tasks"]], st)
    return out


def _closing(st):
    out = _section("General cognitive health guidance", st)
    out.append(_p("Applies to adults generally - not chosen from this patient's findings.", st, "note"))
    out += _bullets([escape(x) for x in GENERAL_GUIDANCE], st)
    out += _section("Medical terminology & clinical context", st)
    out.append(_table([["Medical term", "Definition"]] + [[escape(a), escape(b)] for a, b in TERMS],
                      [58 * mm, PAGE_W - 58 * mm], st))
    out += _section("References", st)
    out += [_p(escape(references.BY_KEY[k]["cite"]), st, "note") for k in CITED]
    out.append(Paragraph("DISCLAIMER: This report was generated by an AI-assisted scoring system and must be reviewed "
                         "and validated by a qualified clinician before clinical use.", st["footer"]))
    return out


def build_pdf(s):
    d = _data(s)
    st = _styles()
    rule_recs = _rule_recommendations(d)
    story = [Paragraph("MONTREAL COGNITIVE ASSESSMENT (MoCA) REPORT", st["title"])]
    story += _patient_block(d, st)
    story += _score_scale(d, st)
    story += _results_table(d, st)
    story += _domain_section(d, st)
    story += _analysis(d, st, rule_recs)
    story += _evidence_section(d, st)
    story += _ai_section(d, st, rule_recs)
    story += _graphs(d, st)
    story += _closing(st)

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
                            topMargin=15 * mm, bottomMargin=15 * mm,
                            title=f"MoCA Assessment Report - Patient {s.patient_id}", author="MoCA AutoScoring")
    doc.build(story)
    return buf.getvalue()


@router.get("/sessions/{session_id}/report.pdf")
def report_pdf(session_id: int, examiner: Examiner = Depends(current_examiner), db: Session = Depends(get_db)):
    s = sessions._examiner_session(db, session_id, examiner)
    missing = not_completed(s)
    if missing:
        raise HTTPException(409, f"The report needs every task completed. Not completed: {', '.join(missing)}. "
                                 "Score these tasks with a correction, or have the patient take the test again.")
    pdf = build_pdf(s)
    name = f"assessment_report_{s.started_at:%Y%m%d_%H%M%S}.pdf"
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"',
                             "Cache-Control": "private, no-store"})
