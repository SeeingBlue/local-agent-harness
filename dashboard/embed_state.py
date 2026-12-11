#!/usr/bin/env python3
"""Embed state.json into index.html as the offline fallback.

index.html reads state.json over HTTP when it can. Opened as a plain file it
cannot fetch, so it falls back to the copy embedded in
<script type="application/json" id="state-sample">. Run this after changing
state.json so the two stay in sync.

Usage:  python3 -I embed_state.py [state.json] [index.html]
Stdlib only. Validates the JSON before writing.
"""
import json
import pathlib
import re
import sys

here = pathlib.Path(__file__).resolve().parent
state_path = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else here / "state.json"
html_path = pathlib.Path(sys.argv[2]) if len(sys.argv) > 2 else here / "index.html"

data = json.loads(state_path.read_text(encoding="utf-8"))
# Compact, and escape "<" so no string in the data can close the script tag.
blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")

src = html_path.read_text(encoding="utf-8")
pattern = re.compile(r'(<script type="application/json" id="state-sample">)(.*?)(</script>)', re.S)
if not pattern.search(src):
    sys.exit(f"embed marker not found in {html_path}")
out = pattern.sub(lambda m: m.group(1) + blob + m.group(3), src, count=1)
html_path.write_text(out, encoding="utf-8")
print(f"embedded {state_path.name} ({len(blob):,} bytes) into {html_path.name}")
