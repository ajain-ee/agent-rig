Real pytest 9 / coverage.py 7.18 output. Regenerate: copy `source/` to a scratch dir, then
`pytest test_basic.py --junitxml=basic.xml --cov=mod --cov-report=xml:cov.xml`,
`pytest test_broken.py --junitxml=collection_error.xml`.
Source files are named so the repo's pytest run does not collect them (see `source/`).
