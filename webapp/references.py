"""
The research and guideline references behind the report's interpretation and recommendations.

These are the sources the supervising professor asked the MoCA RAG to hold, grouped into her six
knowledge collections. Each one goes in knowledge/references/ as a PDF or a text file (the MoCA
manuals stay in knowledge/manuals/). They are not committed: the repo is public and most are
copyrighted.

What is held (December 2026): the full text of Islam 2023, Ratcliffe 2024 and both Atri 2025
guidelines (open access), NICE NG97's recommendations (free to read), and the abstracts only of
Nasreddine 2005, Carson 2018 and Petersen 2018 (their full texts are paywalled). A paid full text
can replace an abstract: save the PDF with the same start of name and delete the abstract file.

`file` is the start of the file's name, so "Islam 2023 - anything.pdf" is found. A reference with
no file is still cited by the report (its rule is written into webapp/pdf_report.py), but the RAG
can't quote it.

    python -m webapp.references      # which files are present and which are still missing
"""

from moca_common import PROJECT_DIR

REFERENCES_DIR = PROJECT_DIR / "knowledge" / "references"

COLLECTIONS = {
    1: "MoCA scoring",
    2: "Normative data",
    3: "Cognitive domains",
    4: "Diagnostic frameworks",
    5: "Clinical recommendations",
    6: "Rehabilitation",
}

REFERENCES = [
    {"key": "nasreddine2005", "short": "Nasreddine et al., 2005", "file": "Nasreddine 2005",
     "collections": [1, 3],
     "cite": "Nasreddine, Z. S., Phillips, N. A., Bédirian, V., et al. (2005). The Montreal Cognitive "
             "Assessment, MoCA: A brief screening tool for mild cognitive impairment. Journal of the American "
             "Geriatrics Society, 53(4), 695–699. https://doi.org/10.1111/j.1532-5415.2005.53221.x",
     "used_for": "Test structure and domains, the original cut-off of 26, the education point"},
    {"key": "moca_official", "short": "MoCA administration and scoring instructions", "file": None,
     "collections": [1],
     "cite": "MoCA Cognition. MoCA test administration and scoring instructions (versions 7.x and 8.x). "
             "https://mocacognition.com",
     "used_for": "Task scoring rules (the manuals in knowledge/manuals/)"},
    {"key": "carson2018", "short": "Carson et al., 2018", "file": "Carson 2018",
     "collections": [2],
     "cite": "Carson, N., Leach, L., & Murphy, K. J. (2018). A re-examination of Montreal Cognitive Assessment "
             "(MoCA) cutoff scores. International Journal of Geriatric Psychiatry, 33(2), 379–388. "
             "https://doi.org/10.1002/gps.4756",
     "used_for": "A cut-off of 23 lowers false positives compared with 26"},
    {"key": "islam2023", "short": "Islam et al., 2023", "file": "Islam 2023",
     "collections": [2],
     "cite": "Islam, N., Hashem, R., Gad, M., et al. (2023). Accuracy of the Montreal Cognitive Assessment tool "
             "for detecting mild cognitive impairment: A systematic review and meta-analysis. Alzheimer's & "
             "Dementia, 19, 3235–3243. https://doi.org/10.1002/alz.13040",
     "used_for": "Sensitivity and specificity at each cut-off (<26: 93.7% and 58.8%; <23 to <25 most accurate)"},
    {"key": "ratcliffe2024", "short": "Ratcliffe et al., 2024", "file": "Ratcliffe 2024",
     "collections": [2, 3],
     "cite": "Ratcliffe, L. N., Hale, A. C., McDonald, T., et al. (2024). The Montreal Cognitive Assessment: "
             "Norms and reliable change indices for standard and MoCA-22 administrations. Archives of Clinical "
             "Neuropsychology, 39, 747–765. https://doi.org/10.1093/arclin/acae013",
     "used_for": "Age and education effects, domain scores less reliable than the total, change over time"},
    {"key": "atri2025_instruments", "short": "Atri et al., 2025a", "file": "Atri 2025 instruments",
     "collections": [4, 5],
     "cite": "Atri, A., Dickerson, B. C., Clevenger, C., et al. (2025). The Alzheimer's Association clinical "
             "practice guideline for the Diagnostic Evaluation, Testing, Counseling, and Disclosure of Suspected "
             "Alzheimer's Disease and Related Disorders (DETeCD-ADRD): Validated clinical assessment "
             "instruments. Alzheimer's & Dementia, 21(1), e14335. https://doi.org/10.1002/alz.14335",
     "used_for": "Screening limits, neuropsychological referral, interpreting domain profiles"},
    {"key": "atri2025_primary", "short": "Atri et al., 2025b", "file": "Atri 2025 primary care",
     "collections": [4, 5],
     "cite": "Atri, A., et al. (2025). The Alzheimer's Association clinical practice guideline for the "
             "Diagnostic Evaluation, Testing, Counseling, and Disclosure of Suspected Alzheimer's Disease and "
             "Related Disorders (DETeCD-ADRD): Executive summary of recommendations for primary care. "
             "Alzheimer's & Dementia. https://doi.org/10.1002/alz.14333",
     "used_for": "Specialist referral, reversible contributors, functional (ADL/IADL) assessment, follow-up"},
    {"key": "nice_ng97", "short": "NICE NG97", "file": "NICE NG97",
     "collections": [5, 6],
     "cite": "National Institute for Health and Care Excellence (2018, reviewed 2025). Dementia: assessment, "
             "management and support for people living with dementia and their carers (NICE guideline NG97). "
             "https://www.nice.org.uk/guidance/ng97",
     "used_for": "Cognitive rehabilitation and stimulation, occupational therapy, carer education and support"},
    {"key": "petersen2018", "short": "Petersen et al., 2018", "file": "Petersen 2018",
     "collections": [4],
     "cite": "Petersen, R. C., Lopez, O., Armstrong, M. J., et al. (2018). Practice guideline update summary: "
             "Mild cognitive impairment. Neurology, 90(3), 126–135. https://doi.org/10.1212/WNL.0000000000004826 "
             "(since retired by the AAN; kept as historical evidence only)",
     "used_for": "Historical evidence on MCI (retired guideline, not used for current recommendations)"},
]

BY_KEY = {r["key"]: r for r in REFERENCES}


def files_for(ref):
    """The reference's files (PDF or text) in knowledge/references/."""
    if not ref["file"] or not REFERENCES_DIR.is_dir():
        return []
    start = ref["file"].lower()
    return [p for p in sorted(REFERENCES_DIR.iterdir())
            if p.suffix.lower() in (".pdf", ".txt") and p.name.lower().startswith(start)]


def short_name(file_name):
    """The citation to show for a passage from this file ("Islam et al., 2023"), or None."""
    for ref in REFERENCES:
        if ref["file"] and file_name.lower().startswith(ref["file"].lower()):
            return ref["short"]
    return None


def status():
    """(reference, its files) for every reference that has a file to collect."""
    return [(ref, files_for(ref)) for ref in REFERENCES if ref["file"]]


if __name__ == "__main__":
    for ref, found in status():
        held = ("abstract only" if all("abstract" in p.name.lower() for p in found) else "full text") if found \
            else "MISSING"
        groups = ", ".join(COLLECTIONS[c] for c in ref["collections"])
        print(f"[{held:<13}] {ref['short']:<24} {groups:<48} file name starts: {ref['file']}")
