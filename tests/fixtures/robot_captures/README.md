# Real robot captures

Put the Phase 0 diagnostics zips from the real robot (`preflight-*.zip`) in this folder.

`tests/integration/test_real_captures.py` replays every zip it finds here: the feedback stream
through the resynchroniser and the decoder, and every dashboard reply through the reply parser.
The test is skipped while the folder holds no zip.
