"""Print the exact runtime distributions of the production image as name==version lines (for pip-audit).

The production image has no pip (D-055), so `pip freeze` cannot be used. Run it inside the image via stdin, which
avoids any shell quoting:  docker run --rm -i --entrypoint python mao:ci - < experiments/rc2/ci/image_freeze.py
The project itself (agent-observability, not on PyPI) is excluded.
"""

import importlib.metadata as md

seen = {}
for dist in md.distributions():
    name = dist.metadata["Name"]
    if not name or name.lower() == "agent-observability":
        continue
    seen[name.lower()] = "%s==%s" % (name, dist.version)
for key in sorted(seen):
    print(seen[key])
