# Research references for the MoCA RAG

The validation, norms and guideline papers behind the PDF report's interpretation and
recommendations, as listed by the supervising professor. "Ask the manual" and the report's AI
sections search them along with the MoCA manuals in `../manuals/`.

Each one is a PDF or a text file: the full text where it is open access (Islam 2023,
Ratcliffe 2024, both Atri 2025 guidelines, NICE NG97's recommendations) and the PubMed abstract
where it is paywalled (Nasreddine 2005, Carson 2018, Petersen 2018). A paid full text can replace
an abstract: save the PDF with the same start of name and delete the abstract file.

The full list, with what each one is used for, is in `webapp/references.py`. To see which are
here and which are missing:

    python -m webapp.references

Name each file as shown there (for example `Carson 2018 - cutoffs.pdf`), then restart the server.

The files are not committed (most are copyrighted and this repo is public). Copy this folder to
each computer that runs or deploys the app.
