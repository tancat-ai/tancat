# RAG corpus

The files in this folder are reference material for the RAG store and the tests.

- `playwright/` - curated Playwright documentation, bundled with the product.
- `sample_docs/` - synthetic sample insurance documents written for TanCat and
  owned by the project. They are not real policies and contain no real personal
  data. The markdown files cover the "personal document" shapes and an
  underwriting guide; the PDFs are synthetic text-bearing documents that keep
  the PDF ingest path exercised.

## Removed: LV= customer documents (2026-12-31)

Until 2026-12-31 this folder also held `lv_docs/`: three real LV= car-insurance
PDFs and four synthetic documents built around them. The owner decided those
documents should not be distributed from the public tree, even though they were
documents the insurer sent him as a customer and publishes online. All seven
files were removed from the public tree and archived privately under
`docs/private/moved-from-public-2026-12-31/lv_docs/` (gitignored, not part of
the public repository), with a manifest naming each file's source path, git
blob id at the base commit and SHA-256.

The public git history was left unchanged by the owner's decision, so old
commits still carry the files. `docs/rag_corpus/sample_docs/` replaces the test
and evaluation coverage with synthetic material the project owns.
